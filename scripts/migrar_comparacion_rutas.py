r"""Agrega a `rutas` las columnas de la comparación estimada con la ruta base de referencia,
y a `paradas` la hora en que se marcó como recolectada.

Es idempotente (puede correrse varias veces) y no borra ni cambia datos: solo
agrega columnas nullable. Las rutas existentes quedan con null (no tienen
comparación guardada).
- distancia_ruta_base_km, duracion_ruta_base_min: ruta base de referencia
  (no es la ruta real de la municipalidad);
- ahorro_km, ahorro_min, ahorro_pct: ahorro ESTIMADO de la optimizada;
- paradas.recolectado_en (timestamptz): cuándo se marcó como recolectada. Las
  paradas recolectadas antes quedan con null.

Uso:
    .\venv\Scripts\python.exe scripts\migrar_comparacion_rutas.py
"""

import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ))

from sqlalchemy import text
from sqlalchemy.engine import Engine

COLUMNAS = (
    "distancia_ruta_base_km",
    "duracion_ruta_base_min",
    "ahorro_km",
    "ahorro_min",
    "ahorro_pct",
)
COLUMNAS_PARADAS = ("recolectado_en",)
SENTENCIAS = (
    *(f"ALTER TABLE rutas ADD COLUMN IF NOT EXISTS {columna} DOUBLE PRECISION" for columna in COLUMNAS),
    "ALTER TABLE paradas ADD COLUMN IF NOT EXISTS recolectado_en TIMESTAMP WITH TIME ZONE",
)


def migrar(engine: Engine) -> None:
    with engine.begin() as c:
        for sentencia in SENTENCIAS:
            c.execute(text(sentencia))


def main() -> None:
    from app.database import engine

    migrar(engine)
    print("rutas: " + ", ".join(COLUMNAS) + " al día.")
    print("paradas: " + ", ".join(COLUMNAS_PARADAS) + " al día.")


if __name__ == "__main__":
    main()
