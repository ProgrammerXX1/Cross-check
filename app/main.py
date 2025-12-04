# app/main.py
from fastapi import FastAPI
from fastapi.responses import ORJSONResponse
from fastapi.middleware.cors import CORSMiddleware

from .core.logger import logger

from .routers import (
    check_cross,
    check_pair
)

app = FastAPI(
    title="Plagiarism",
    default_response_class=ORJSONResponse,
)


app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],   # при необходимости потом сузить
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

logger.info("=== main_ops started ===")

app.include_router(check_cross.router)
app.include_router(check_pair.router)

