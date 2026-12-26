"""Shared validation for HTTP, workflow and voice call sites (no client-supplied owner)."""
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from .time_rules import zone, clock

Label=Annotated[str,StringConstraints(strip_whitespace=True,min_length=1,max_length=160)]
Text=Annotated[str,StringConstraints(strip_whitespace=True,min_length=1,max_length=14000)]
Key=Annotated[str,StringConstraints(strip_whitespace=True,min_length=1,max_length=64,pattern=r"^[\w -]+$")]
Tag=Annotated[str,StringConstraints(strip_whitespace=True,min_length=1,max_length=48)]
Oid=Annotated[str,StringConstraints(pattern=r"^[0-9a-fA-F]{24}$")]
Mode=Literal["general","study","coding","interview","planner"]
Repeat=Literal["none","daily","weekly"]

class Model(BaseModel):
    model_config=ConfigDict(extra="forbid",str_strip_whitespace=True)
    @field_validator("*",mode="before")
    @classmethod
    def no_explicit_null(cls,value):
        if value is None: raise ValueError("Omit unanswered fields; null is not a value.")
        return value

class Settings(Model):
    mode:Mode|None=None
    private_session:bool|None=None
    timezone:Label|None=None
    spoken_language:Tag|None=None
    transcript_script:Tag|None=None
    response_language:Tag|None=None
    voice:Tag|None=None
    brevity:Literal["short","balanced","detailed"]|None=None
    briefing_enabled:bool|None=None
    briefing_time:Tag|None=None
    quiet_start:Tag|None=None
    quiet_end:Tag|None=None
    briefing_sources:list[Literal["tasks","weather","calendar"]]|None=Field(default=None,max_length=3)
    weather_city:Label|None=None

    @field_validator("timezone")
    @classmethod
    def valid_zone(cls,value):
        zone(value);return value
    @field_validator("briefing_time","quiet_start","quiet_end")
    @classmethod
    def valid_clock(cls,value):
        return clock(value).strftime("%H:%M")

class Source(Model):
    source_conversation_id:Oid|None=None
    source_message_ids:list[Oid]=Field(default_factory=list,max_length=20)

class Memory(Source):
    key:Key
    value:Label
    confirmed:Literal[True]

class Note(Source):
    title:Label
    content:Text
    tags:list[Tag]=Field(default_factory=list,max_length=20)

class NoteEdit(Model):
    title:Label|None=None
    content:Text|None=None
    tags:list[Tag]|None=Field(default=None,max_length=20)

class Reminder(Source):
    title:Label
    remind_at:Label
    timezone:Label|None=None
    recurrence:Repeat="none"

class ReminderEdit(Model):
    action:Literal["edit","snooze","complete","cancel"]
    title:Label|None=None
    remind_at:Label|None=None
    timezone:Label|None=None
    recurrence:Repeat|None=None
    minutes:int|None=Field(default=None,ge=1,le=10080)

class Project(Model):
    title:Label
    goal:Text
    milestones:list[Label]=Field(default_factory=list,max_length=30)

class ProjectEdit(Model):
    action:Literal["add","finish","reopen","progress"]
    task:Label|None=None
    task_id:Oid|None=None
    update:Label|None=None
