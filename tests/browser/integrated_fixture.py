"""Only an in-memory database and synthetic accounts. Never run against production."""
import os
import mongomock
import uvicorn

os.environ['SERVE_FRONTEND'] = '1'
os.environ['JWT_SECRET'] = 'test-only-local-integration-secret-no-production-use'
os.environ['GEMINI_API_KEY'] = ''
os.environ['GOOGLE_CLIENT_ID'] = ''
os.environ['MONGODB_URI'] = ''
os.environ['VOICE_SHARED_BUDGETS'] = 'false'
os.environ['VOICE_SHARED_RATE_LIMITS'] = 'false'
from app.database import mongodb
mongodb._db = mongomock.MongoClient().voice_test
mongodb._db.users.create_index('email', unique=True)
from app.main import app
from app.routers.platform import init_indexes
init_indexes(mongodb._db)
if __name__ == '__main__':
    uvicorn.run(app,host='127.0.0.1',port=int(os.getenv('SMOKE_PORT','10087')),log_level='warning')
