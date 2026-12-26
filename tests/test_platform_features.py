"""Platform release checks. No provider, production credentials or network calls."""
import base64
from datetime import timedelta
from unittest.mock import Mock
import pytest
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient
from app.routers import platform
from app.services import platform_push as push,platform_sessions as sessions

@pytest.fixture
def setup(monkeypatch):
    mm=pytest.importorskip("mongomock",reason="pip install -r tests/platform-requirements.txt")
    db=mm.MongoClient(tz_aware=True).assistant
    monkeypatch.setattr(platform.mongodb,'get_database',lambda:db)
    platform.init_indexes(db)
    def user(authorization:str=Header()):
        token=authorization.removeprefix("Bearer ")
        if token not in ("test-a","test-b"):raise HTTPException(401)
        uid=token[-1]
        try:sessions.ensure_session(token,uid,(sessions.now()+timedelta(days=1)).timestamp(),db=db)
        except sessions.RevokedSession:raise HTTPException(401)
        return {"id":uid}
    app=FastAPI();app.include_router(platform.build_router(user));return TestClient(app),db

def h(account):return {"Authorization":"Bearer test-"+account}

def subscription(endpoint="https://fcm.googleapis.com/fcm/send/test"):
    key=lambda b:base64.urlsafe_b64encode(b).decode().rstrip('=')
    return {"endpoint":endpoint,"keys":{"auth":key(bytes(16)),"p256dh":key(bytes([4])+bytes(64))}}

@pytest.mark.parametrize('endpoint',['http://fcm.googleapis.com/x','https://127.0.0.1/x','https://fcm.googleapis.com.example.com/x','https://user@fcm.googleapis.com/x','https://fcm.googleapis.com:444/x','https://fcm.googleapis.com/'])
def test_only_supported_https_push_hosts(endpoint):
    with pytest.raises(ValueError):push.validate_subscription(subscription(endpoint))

def test_push_keys_validated():
    assert push.validate_subscription(subscription())==subscription()
    invalid=subscription();invalid['keys']['auth']='too-short'
    with pytest.raises(ValueError):push.validate_subscription(invalid)

def test_wont_upload_transcripts_or_unbounded_times(setup):
    c,_=setup;url='/api/platform/metrics'; good={"name":"barge_stop_ms","value":33}
    assert c.post(url,headers=h('a'),json={"samples":[dict(good,text="private")]}).status_code==422
    assert c.post(url,headers=h('a'),json={"samples":[dict(good,value=-1)]}).status_code==422
    assert c.post(url,headers=h('a'),json={"samples":[good]*61}).status_code==422
    assert c.post(url,headers=h('a'),json={"samples":[good,dict(good,value=44),dict(good,value=59)]}).status_code==201
    assert c.get(url,headers=h('b')).json()['summary']=={}
    assert c.get(url,headers=h('a')).json()['summary']['barge_stop_ms']=={'n':3,'p50':44,'p95':59}
    assert c.post(url,headers=h('a'),json={"samples":[good]}).status_code==429

def test_devices_scope_and_revoked_token_remains_revoked(setup):
    c,_=setup;url='/api/platform/devices';ka=sessions.session_key('test-a')
    assert c.get(url,headers=h('a')).json()['devices'][0]['current']
    assert c.delete(url+'/'+ka,headers=h('b')).status_code==404
    assert c.put(url+'/current',headers=h('a'),json={'label':'Laptop'}).json()=={'saved':True}
    assert c.get(url,headers=h('a')).json()['devices'][0]['label']=='Laptop'
    assert c.delete(url+'/current',headers=h('a')).status_code==200
    assert c.get(url,headers=h('a')).status_code==401
    assert c.get(url,headers=h('b')).status_code==200

def test_profile_isolated_and_unsupported_voice_rejected(setup):
    c,_=setup;url='/api/platform/voice'
    assert c.put(url,headers=h('a'),json={'voice':'NotReal'}).status_code==422
    assert c.put(url,headers=h('a'),json={'voice':'Charon','responseLanguage':'mr'}).status_code==200
    assert c.get(url,headers=h('b')).json()['settings']['voice']=='Puck'
    assert c.get(url,headers=h('a')).json()['settings']['responseLanguage']=='mr'

def test_transcript_export_scope_and_projection(setup):
    c,db=setup; chat=platform.mongodb.create_conversation('a','A')
    db.messages.insert_one({'user_id':'a','conversation_id':chat['id'],'role':'user','text':'owned','token':'secret'})
    db.messages.insert_one({'user_id':'b','conversation_id':chat['id'],'role':'user','text':'cross-user'})
    url='/api/platform/export/'+chat['id'];assert c.get(url,headers=h('b')).status_code==404
    out=c.get(url,headers=h('a'));assert out.status_code==200 and 'owned' in out.text and 'secret' not in out.text and 'cross-user' not in out.text
    assert out.headers['Cache-Control']=='no-store'

def test_retention_off_by_default_and_owned_only(setup):
    c,db=setup; old=sessions.now()-timedelta(days=40)
    for uid in ['a','b']:db.conversations.insert_one({'user_id':uid,'updated_at':old})
    assert sessions.run_retention_batch(db)==0
    assert c.put('/api/platform/retention',headers=h('a'),json={'days':7}).status_code==200
    assert sessions.run_retention_batch(db)==1
    assert db.conversations.count_documents({'user_id':'b'})==1

def test_push_subscribe_unsubscribe_dedup_and_expiry(setup,monkeypatch):
    c,db=setup;monkeypatch.setattr(push,'config',lambda:{'public_key':'mock-public'})
    data=subscription();url='/api/platform/push/subscriptions'
    assert c.post(url,headers=h('a'),json=data).status_code==201
    assert c.post(url,headers=h('b'),json=data).status_code==409
    sender=Mock();push.deliver_notification('a','note-1',db=db,sender=sender);push.deliver_notification('a','note-1',db=db,sender=sender)
    assert sender.call_count==1 and sender.call_args.args[1]=={'id':'note-1','kind':'notification'}
    assert db.platform_push_jobs.find_one()['state']=='accepted'
    class Gone(Exception):response=type('Response',(),{'status_code':410})()
    push.deliver_notification('a','note-2',db=db,sender=Mock(side_effect=Gone()))
    assert not db.platform_push.find_one()
    assert db.platform_push_jobs.find_one({'notification_id':'note-2'})['state']=='expired'

def test_push_failure_is_retried_without_duplicate_success(setup,monkeypatch):
    c,db=setup;monkeypatch.setattr(push,'config',lambda:{'public_key':'mock-public'})
    assert c.post('/api/platform/push/subscriptions',headers=h('a'),json=subscription()).is_success
    push.deliver_notification('a','issue',db=db,sender=Mock(side_effect=TimeoutError))
    record=db.platform_push_jobs.find_one();assert not record['done'] and record['state']=='retry'
    db.platform_push_jobs.update_one({'_id':record['_id']},{'$set':{'next':sessions.now()-timedelta(seconds=2)}})
    ok=Mock();monkeypatch.setattr(push,'_websend',ok);push.retry_pending(db);push.retry_pending(db)
    assert ok.call_count==1 and db.platform_push_jobs.find_one()['state']=='accepted'

def test_erasure_requires_correct_phrase_and_recent_matching_auth(setup,monkeypatch):
    c,db=setup;url='/api/platform/account-erasure'
    from app.services import auth
    monkeypatch.setattr(auth,'decode_access_token',lambda _:{"sub":"a","iat":0})
    assert c.post(url,headers=h('a'),json={'confirmation':'no'}).status_code==422
    body={'confirmation':'DELETE MY ACCOUNT'}
    assert c.post(url,headers=h('a'),json=body).status_code==403
    monkeypatch.setattr(auth,'decode_access_token',lambda _:{"sub":"a","iat":int(sessions.now().timestamp())})
    assert c.post(url,headers=h('a'),json=body).status_code==202
    assert c.get('/api/platform/devices',headers=h('a')).status_code==401
    assert c.get('/api/platform/devices',headers=h('b')).status_code==200
    assert db.platform_erasure.find_one({'_id':'a'})['state']=='pending'

def test_cross_account_erasure_and_late_write_sweep(setup,tmp_path):
    from bson import ObjectId
    import hashlib
    _,db=setup; a,b=str(ObjectId()),str(ObjectId())
    for uid in [a,b]:
        db.users.insert_one({'_id':ObjectId(uid)})
        db.notes.insert_one({'user_id':uid,'body':'sample'})
        db.action_grants.insert_one({'user':uid,'cap':'calendar_read'})
        db.knowledge_usage.insert_one({'_id':uid+':file:0'})
        db.voice_budgets.insert_one({'_id':uid})
        folder=tmp_path/hashlib.sha256(uid.encode()).hexdigest();folder.mkdir();(folder/'sample.mp3').write_bytes(b'fake')
    sessions.queue_erasure(db,a)
    assert sessions.retry_pending_erasure(db,tmp_path)==1
    assert db.notes.count_documents({'user_id':a})==0
    assert db.users.find_one({'_id':ObjectId(b)}) and not db.users.find_one({'_id':ObjectId(a)})
    assert db.knowledge_usage.count_documents({})==1
    assert db.action_grants.count_documents({'user':b})==1 and db.voice_budgets.count_documents({'_id':b})==1
    assert not (tmp_path/hashlib.sha256(a.encode()).hexdigest()).exists()
    assert (tmp_path/hashlib.sha256(b.encode()).hexdigest()/'sample.mp3').is_file()
    db.notes.insert_one({'user_id':a,'body':'late flush'})
    db.platform_erasure.update_one({'_id':a},{'$set':{'next_at':sessions.now()-timedelta(seconds=5)}})
    assert sessions.retry_pending_erasure(db,tmp_path)==1
    assert db.notes.count_documents({'user_id':a})==0 and db.platform_erasure.find_one({'_id':a})['state']=='complete'
