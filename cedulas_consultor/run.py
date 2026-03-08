"""
Punto de entrada del servidor.
Ejecutar: python run.py
"""
import uvicorn
from app.config import get_config

if __name__ == "__main__":
    config = get_config()
    host = "0.0.0.0" if config.ALLOW_NETWORK_ACCESS else config.HOST
    uvicorn.run(
        "app.main:app",
        host=host,
        port=config.PORT,
        reload=False,  # No usar reload en producción
        log_level="info",
    )
