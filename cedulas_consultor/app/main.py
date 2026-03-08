"""
Punto de entrada de la aplicación FastAPI.

Inicia el servidor con:
    python run.py
    (o directamente: uvicorn app.main:app --reload)

WebSocket en /ws:
    Los clientes de UI se conectan aquí para recibir eventos en tiempo real.
    El servidor hace broadcast de todos los eventos de estado del procesador.
"""
from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.api import routes_export, routes_files, routes_jobs
from app.business.processor import ProcessorManager
from app.config import get_config
from app.logging_config import setup_logging
from app.persistence.dao import JobDAO, RecordDAO
from app.persistence.database import initialize_database

logger = logging.getLogger(__name__)
config = get_config()


def create_app() -> FastAPI:
    """Factory de la aplicación. Permite tests sin efectos secundarios."""
    setup_logging(config.LOGS_DIR)

    # Inicializar DB
    initialize_database(config.DB_PATH)

    # DAOs
    job_dao = JobDAO(config.DB_PATH)
    record_dao = RecordDAO(config.DB_PATH)

    # Gestor de procesamiento
    processor_manager = ProcessorManager(config.DB_PATH)

    # WebSocket connection manager
    ws_manager = WebSocketConnectionManager()

    # Registrar callback de eventos: enviar a todos los clientes WebSocket
    def on_event(event: dict) -> None:
        asyncio.create_task(ws_manager.broadcast(event))

    processor_manager.register_event_callback(on_event)

    # Crear app FastAPI
    app = FastAPI(
        title="Cédulas Consultor",
        description="Sistema de consulta masiva de cédulas — uso interno",
        version="1.0.0",
        docs_url="/docs",
        redoc_url="/redoc",
    )

    # CORS: solo localhost (no expuesto a internet)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:8000", "http://127.0.0.1:8000"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Configurar inyección de dependencias en routers
    routes_files.setup(job_dao, record_dao)
    routes_jobs.setup(processor_manager, job_dao, record_dao)
    routes_export.setup(job_dao, record_dao)

    # Registrar routers
    app.include_router(routes_files.router)
    app.include_router(routes_jobs.router)
    app.include_router(routes_export.router)

    # WebSocket endpoint
    @app.websocket("/ws")
    async def websocket_endpoint(websocket: WebSocket):
        await ws_manager.connect(websocket)
        try:
            while True:
                # Mantener conexión viva; el servidor es quien envía
                await websocket.receive_text()
        except WebSocketDisconnect:
            ws_manager.disconnect(websocket)

    # Servir UI estática
    static_dir = Path(__file__).parent / "static"
    app.mount("/", StaticFiles(directory=str(static_dir), html=True), name="static")

    @app.on_event("startup")
    async def startup():
        logger.info("Cédulas Consultor iniciado en http://%s:%s", config.HOST, config.PORT)

    @app.on_event("shutdown")
    async def shutdown():
        logger.info("Apagando servidor...")

    return app


class WebSocketConnectionManager:
    """Gestiona conexiones WebSocket activas y hace broadcast de eventos."""

    def __init__(self) -> None:
        self._connections: list[WebSocket] = []

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        self._connections.append(websocket)
        logger.debug("WebSocket conectado. Total: %d", len(self._connections))

    def disconnect(self, websocket: WebSocket) -> None:
        if websocket in self._connections:
            self._connections.remove(websocket)
        logger.debug("WebSocket desconectado. Total: %d", len(self._connections))

    async def broadcast(self, message: dict) -> None:
        """Envía un mensaje JSON a todos los clientes conectados."""
        payload = json.dumps(message, ensure_ascii=False, default=str)
        disconnected = []
        for ws in self._connections:
            try:
                await ws.send_text(payload)
            except Exception:
                disconnected.append(ws)
        for ws in disconnected:
            self.disconnect(ws)


app = create_app()
