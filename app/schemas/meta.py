from typing import Literal

from pydantic import BaseModel


class RootResponse(BaseModel):
    name: str
    version: str
    docs_url: str


class HealthResponse(BaseModel):
    status: Literal["ok"]
