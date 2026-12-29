"""The arguments of the engine's tasks: the id of the row that decides."""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, Field


class ReceiveArgs(BaseModel):
    """Nothing: the waiting calls of the run's organisation."""


class PollArgs(BaseModel):
    checkpoint_id: UUID


class SendArgs(BaseModel):
    delivery_id: UUID
    #: ``connection:slot``: how many sends of one connection run at once.
    slot: str = ""


class ProvisionArgs(BaseModel):
    operation_id: UUID


class FileArgs(BaseModel):
    """One file of a record of another application, as its list named it."""

    taker: str = Field(max_length=80)
    connection_id: UUID
    resource: str = Field(pattern=r"^[A-Za-z0-9_-]{1,100}$")
    record_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,100}$")
    file_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,100}$")
    name: str = Field(max_length=300)
    size: int = Field(ge=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class CheckArgs(BaseModel):
    check_id: UUID
    #: The answering connection: one question of one connection at a time.
    slot: str = ""
