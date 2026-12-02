r"""Cambia la ubicación del contenedor prototipo PROTO-UTP (punto crítico + sensor).

Actualiza, en UNA sola transacción, todos los lugares donde se guarda su ubicación:
- puntos_criticos.ubicacion (geometría PostGIS, SRID 4326; de ahí salen lat/lon);
- puntos_criticos.este_utm17s / norte_utm17s (UTM zona 17S, calculadas con PostGIS,
  igual que las del listado oficial);
- nodos.latitud / nodos.longitud del sensor vinculado (puntos_criticos.nodo_id);
- puntos_criticos.referencia, solo si se pasa --referencia;
- puntos_criticos.direccion (lo que la app muestra en "Dirección"), solo si se
  pasa --direccion.

No toca el historial: los reportes de campo ya guardados conservan su GPS y su
distancia al punto de ese momento.

Valida que las coordenadas caigan dentro del rango del distrito de Trujillo (el
mismo que usa scripts/crear_punto_prototipo.py). Muestra la ubicación anterior y
la nueva y pide confirmación (--si para no preguntar). Al final dice si la matriz
de distancias OSRM (data/matriz_distancias.json) cubre el punto o si se usa el
respaldo aproximado.

El punto y el sensor deben existir: si no, primero corre crear_punto_prototipo.py.

Uso:
    .\venv\Scripts\python.exe scripts\ubicar_prototipo.py --lat -8.1105 --lon -79.0275
    .\venv\Scripts\python.exe scripts\ubicar_prototipo.py --lat -8.1105 --lon -79.0275 --referencia "Puerta 2, UTP" --si
    .\venv\Scripts\python.exe scripts\ubicar_prototipo.py --lat -8.1105 --lon -79.0275 --direccion "Calle X 123, Trujillo"
"""

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from sqlalchemy import text
from sqlalchemy.engine import Engine

from crear_punto_prototipo import CODIGO, LAT_MAX, LAT_MIN, LON_MAX, LON_MIN, CoordenadaInvalida, validar

# UTM zona 17S (WGS84), la del listado oficial de puntos críticos.
SRID_UTM_17S = 32717


class PrototipoNoExiste(RuntimeError):
    pass


@dataclass
class Ubicacion:
    lat: float
    lon: float
    este_utm17s: int | None
    norte_utm17s: int | None
    nodo_lat: float
    nodo_lon: float
    referencia: str | None
    direccion: str


def validar_en_trujillo(lat: float, lon: float) -> None:
    """Lanza CoordenadaInvalida si no son coordenadas válidas o caen fuera de Trujillo."""
    if validar(lat, lon):  # True = fuera del rango del distrito
        raise CoordenadaInvalida(
            f"lat={lat}, lon={lon} caen fuera del distrito de Trujillo "
            f"(lat {LAT_MIN}..{LAT_MAX}, lon {LON_MIN}..{LON_MAX}). Revisa el orden y el signo."
        )


def leer(conexion) -> Ubicacion:
    fila = conexion.execute(
        text(
            "SELECT ST_Y(p.ubicacion), ST_X(p.ubicacion), p.este_utm17s, p.norte_utm17s, "
            "n.latitud, n.longitud, p.referencia, p.direccion "
            "FROM puntos_criticos p JOIN nodos n ON n.id = p.nodo_id "
            "WHERE p.codigo_unico = :codigo"
        ),
        {"codigo": CODIGO},
    ).first()
    if fila is None:
        raise PrototipoNoExiste(
            f"No existe el punto {CODIGO} con su sensor vinculado. "
            "Créalo primero con scripts/crear_punto_prototipo.py."
        )
    return Ubicacion(*fila)


def ubicacion_actual(engine: Engine) -> Ubicacion:
    with engine.connect() as conexion:
        return leer(conexion)


def ubicar(
    engine: Engine,
    lat: float,
    lon: float,
    referencia: str | None = None,
    direccion: str | None = None,
) -> tuple[Ubicacion, Ubicacion]:
    """Actualiza la ubicación en una sola transacción. Devuelve (anterior, nueva).

    `referencia` y `direccion` solo se cambian si se pasan (None = se conservan).
    """
    validar_en_trujillo(lat, lon)
    if direccion is not None:
        direccion = direccion.strip()
        if not direccion:
            raise CoordenadaInvalida("--direccion no puede estar vacía")
    with engine.begin() as conexion:
        anterior = leer(conexion)
        geometria = "ST_SetSRID(ST_MakePoint(:lon, :lat), 4326)"
        conexion.execute(
            text(
                f"UPDATE puntos_criticos SET ubicacion = {geometria}, "
                f"este_utm17s = round(ST_X(ST_Transform({geometria}, {SRID_UTM_17S}))), "
                f"norte_utm17s = round(ST_Y(ST_Transform({geometria}, {SRID_UTM_17S}))), "
                "referencia = COALESCE(:referencia, referencia), "
                "direccion = COALESCE(:direccion, direccion) "
                "WHERE codigo_unico = :codigo"
            ),
            {"lat": lat, "lon": lon, "referencia": referencia, "direccion": direccion, "codigo": CODIGO},
        )
        conexion.execute(
            text(
                "UPDATE nodos SET latitud = :lat, longitud = :lon "
                "WHERE id = (SELECT nodo_id FROM puntos_criticos WHERE codigo_unico = :codigo)"
            ),
            {"lat": lat, "lon": lon, "codigo": CODIGO},
        )
        nueva = leer(conexion)
    return anterior, nueva


def estado_matriz(lat: float, lon: float, cache: dict | None = None) -> str:
    """Explica si la matriz OSRM guardada cubre a PROTO-UTP en esta ubicación."""
    from app.services import distancias_service as ds

    cache = cache if cache is not None else ds.cargar_cache()
    respaldo = (
        "Mientras tanto la ruta del conductor usa la matriz mixta (metodo_distancia "
        "\"osrm_parcial\"): distancias por calles (OSRM) entre los puntos oficiales y "
        f"haversine × OPTIMIZADOR_FACTOR_CIRCUITO para los pares con {CODIGO}. "
        "El reparto por turno no usa el prototipo, así que no le afecta."
    )
    recalcular = (
        "Para tener distancias por calles también para el prototipo, recalcula la matriz "
        "(usa el servidor OSRM configurado; reanuda si se corta):\n"
        "    .\\venv\\Scripts\\python.exe scripts\\calcular_matriz_distancias.py --desde-cero"
    )
    if cache is None:
        return f"No hay matriz OSRM guardada ({ds.archivo_cache()}): se usa haversine × factor para todo."
    if CODIGO not in cache["codigos"]:
        return f"La matriz OSRM guardada no incluye {CODIGO}. No hace falta recalcularla. {respaldo}\n{recalcular}"
    if cache.get("coordenadas", {}).get(CODIGO) == ds.clave_coordenada(lat, lon):
        return f"La matriz OSRM incluye {CODIGO} con esta ubicación: está al día."
    return (
        f"La matriz OSRM incluye {CODIGO} pero con la ubicación anterior: para ese punto ya no se usa "
        f"(se ignora automáticamente). {respaldo}\n{recalcular}"
    )


def _texto(u: Ubicacion) -> str:
    return (
        f"lat={u.lat:.6f}, lon={u.lon:.6f} | UTM 17S este={u.este_utm17s}, norte={u.norte_utm17s} | "
        f"sensor lat={u.nodo_lat:.6f}, lon={u.nodo_lon:.6f} | referencia={u.referencia!r} | "
        f"direccion={u.direccion!r}"
    )


def main(argv: list[str] | None = None, engine: Engine | None = None, preguntar=input) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--lat", type=float, required=True, help="Latitud real del contenedor (WGS84)")
    parser.add_argument("--lon", type=float, required=True, help="Longitud real del contenedor (WGS84)")
    parser.add_argument("--referencia", help="Texto de referencia del lugar (opcional)")
    parser.add_argument("--direccion", help="Dirección que muestra la app (opcional)")
    parser.add_argument("--si", action="store_true", help="No pedir confirmación")
    args = parser.parse_args(argv)

    if engine is None:
        from app.database import engine

    try:
        validar_en_trujillo(args.lat, args.lon)
        if args.direccion is not None and not args.direccion.strip():
            raise CoordenadaInvalida("--direccion no puede estar vacía")
        anterior = ubicacion_actual(engine)
    except (CoordenadaInvalida, PrototipoNoExiste) as error:
        print(f"ERROR: {error}")
        return 1

    print(f"{CODIGO} ahora:  {_texto(anterior)}")
    print(f"{CODIGO} nueva:  lat={args.lat:.6f}, lon={args.lon:.6f}"
          + (f" | referencia={args.referencia!r}" if args.referencia is not None else "")
          + (f" | direccion={args.direccion.strip()!r}" if args.direccion is not None else ""))
    if not args.si and preguntar("¿Actualizar la ubicación? Escribe 'si' para confirmar: ").strip().lower() != "si":
        print("Cancelado: no se cambió nada.")
        return 0

    _, nueva = ubicar(engine, args.lat, args.lon, args.referencia, args.direccion)
    print(f"Actualizado:     {_texto(nueva)}")
    print(estado_matriz(args.lat, args.lon))
    return 0


if __name__ == "__main__":
    sys.exit(main())
