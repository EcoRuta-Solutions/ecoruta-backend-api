r"""Borra los datos generados durante una prueba, en un rango de fecha y hora de Lima.

Por defecto es una VISTA PREVIA: hace los borrados dentro de una transacción y la
revierte (ROLLBACK), así los números son exactos pero no cambia nada. Solo borra
con --ejecutar y confirmación (--si para no preguntar).

Qué borra (todo dentro de [--desde, --hasta]):
1. paradas de las rutas que se borran, y esas rutas: las NO iniciadas (no
   "en_proceso" ni "completado") cuya hora_inicio cae en el rango. Las iniciadas
   solo con --incluir-rutas-iniciadas;
2. alertas cuya creada_en cae en el rango;
3. lecturas del sensor cuyo timestamp cae en el rango;
4. reportes de campo cuyo creado_en cae en el rango.
Con --codigo (p. ej. PROTO-UTP) se limita a ese punto: sus alertas, sus reportes,
las lecturas de SU sensor y solo las rutas que tienen una parada en ese punto.
Sin --codigo aplica a todos los puntos (la vista previa lo avisa).

Nunca toca usuarios, camiones, conductores, puntos críticos, zonas de ruta ni
nodos/sensores.

Fechas en hora de Lima (America/Lima), ambos extremos incluidos:
- "2026-11-29": --desde = desde las 00:00; --hasta = hasta el final de ese día;
- "2026-11-29 08:30" (o con "T"): hasta ese minuto inclusive;
- "2026-11-29 08:30:15": hasta ese segundo inclusive.

Uso:
    .\venv\Scripts\python.exe scripts\limpiar_datos_prueba.py --desde 2026-11-29 --hasta 2026-11-29 --codigo PROTO-UTP
    .\venv\Scripts\python.exe scripts\limpiar_datos_prueba.py --desde "2026-11-29 08:00" --hasta "2026-11-29 12:30" --codigo PROTO-UTP --ejecutar
"""

import argparse
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ))

from sqlalchemy import bindparam, text
from sqlalchemy.engine import Engine

LIMA = ZoneInfo("America/Lima")
ESTADOS_INICIADOS = ("en_proceso", "completado")
TABLAS = ("paradas", "rutas", "alertas", "lecturas", "reportes_campo")

# (formato, cuánto se suma al --hasta para volverlo exclusivo)
FORMATOS = (
    ("%Y-%m-%d %H:%M:%S", timedelta(seconds=1)),
    ("%Y-%m-%dT%H:%M:%S", timedelta(seconds=1)),
    ("%Y-%m-%d %H:%M", timedelta(minutes=1)),
    ("%Y-%m-%dT%H:%M", timedelta(minutes=1)),
    ("%Y-%m-%d", timedelta(days=1)),
)


class FiltroInvalido(ValueError):
    pass


@dataclass(frozen=True)
class Filtro:
    desde: datetime  # con zona horaria, inclusive
    hasta: datetime  # con zona horaria, EXCLUSIVO
    codigo: str | None = None
    incluir_rutas_iniciadas: bool = False


def momento(texto: str, es_fin: bool) -> datetime:
    """Fecha/hora de Lima. Para --hasta devuelve el límite exclusivo (incluye ese día/minuto/segundo)."""
    texto = texto.strip()
    for formato, paso in FORMATOS:
        try:
            valor = datetime.strptime(texto, formato).replace(tzinfo=LIMA)
        except ValueError:
            continue
        return valor + paso if es_fin else valor
    raise FiltroInvalido(f"Fecha inválida: {texto!r}. Usa AAAA-MM-DD o AAAA-MM-DD HH:MM[:SS] (hora de Lima).")


def crear_filtro(desde: str, hasta: str, codigo: str | None = None, incluir_rutas_iniciadas: bool = False) -> Filtro:
    filtro = Filtro(
        momento(desde, es_fin=False),
        momento(hasta, es_fin=True),
        codigo.strip().upper() if codigo else None,
        incluir_rutas_iniciadas,
    )
    if filtro.desde >= filtro.hasta:
        raise FiltroInvalido("--desde debe ser anterior a --hasta")
    return filtro


def _ids_rutas(conexion, filtro: Filtro, punto_id: int | None) -> list[int]:
    """Rutas a borrar. Se eligen ANTES de borrar paradas (el filtro por punto las usa)."""
    sql = (
        "SELECT r.id FROM rutas r "
        "WHERE r.hora_inicio >= :desde_local AND r.hora_inicio < :hasta_local"
    )
    parametros = {
        # rutas.hora_inicio no tiene zona: es hora local de Lima.
        "desde_local": filtro.desde.astimezone(LIMA).replace(tzinfo=None),
        "hasta_local": filtro.hasta.astimezone(LIMA).replace(tzinfo=None),
    }
    sentencia_extra = []
    if not filtro.incluir_rutas_iniciadas:
        sql += " AND lower(trim(r.estado)) NOT IN :iniciados"
        parametros["iniciados"] = ESTADOS_INICIADOS
        sentencia_extra.append(bindparam("iniciados", expanding=True))
    if punto_id is not None:
        sql += " AND EXISTS (SELECT 1 FROM paradas x WHERE x.ruta_id = r.id AND x.punto_critico_id = :punto)"
        parametros["punto"] = punto_id
    sentencia = text(sql).bindparams(*sentencia_extra)
    return [fila[0] for fila in conexion.execute(sentencia, parametros)]


def limpiar(engine: Engine, filtro: Filtro, ejecutar: bool = False) -> dict[str, int]:
    """Borra (o, con ejecutar=False, simula y revierte). Devuelve filas por tabla."""
    conexion = engine.connect()
    transaccion = conexion.begin()
    try:
        punto_id = nodo_id = None
        if filtro.codigo:
            fila = conexion.execute(
                text("SELECT id, nodo_id FROM puntos_criticos WHERE codigo_unico = :codigo"),
                {"codigo": filtro.codigo},
            ).first()
            if fila is None:
                raise FiltroInvalido(f"No existe el punto {filtro.codigo}")
            punto_id, nodo_id = fila

        rango = {"desde": filtro.desde, "hasta": filtro.hasta}
        del_punto = " AND punto_critico_id = :punto" if punto_id is not None else ""
        filas = {}

        ids = _ids_rutas(conexion, filtro, punto_id)
        if ids:
            por_ids = {"ids": ids}
            filas["paradas"] = conexion.execute(
                text("DELETE FROM paradas WHERE ruta_id IN :ids").bindparams(bindparam("ids", expanding=True)),
                por_ids,
            ).rowcount
            filas["rutas"] = conexion.execute(
                text("DELETE FROM rutas WHERE id IN :ids").bindparams(bindparam("ids", expanding=True)),
                por_ids,
            ).rowcount
        else:
            filas["paradas"] = filas["rutas"] = 0

        filas["alertas"] = conexion.execute(
            text(f"DELETE FROM alertas WHERE creada_en >= :desde AND creada_en < :hasta{del_punto}"),
            {**rango, "punto": punto_id},
        ).rowcount

        if punto_id is not None and nodo_id is None:
            filas["lecturas"] = 0  # el punto no tiene sensor
        else:
            del_nodo = " AND nodo_id = :nodo" if punto_id is not None else ""
            filas["lecturas"] = conexion.execute(
                text(f"DELETE FROM lecturas WHERE timestamp >= :desde AND timestamp < :hasta{del_nodo}"),
                {**rango, "nodo": nodo_id},
            ).rowcount

        filas["reportes_campo"] = conexion.execute(
            text(f"DELETE FROM reportes_campo WHERE creado_en >= :desde AND creado_en < :hasta{del_punto}"),
            {**rango, "punto": punto_id},
        ).rowcount

        if ejecutar:
            transaccion.commit()
        else:
            transaccion.rollback()
        return filas
    except Exception:
        transaccion.rollback()
        raise
    finally:
        conexion.close()


def _imprimir(filas: dict[str, int], titulo: str) -> None:
    print(titulo)
    for tabla in TABLAS:
        print(f"  {tabla:<15} {filas.get(tabla, 0)}")


def main(argv: list[str] | None = None, engine: Engine | None = None, preguntar=input) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--desde", required=True, help="Inicio (hora de Lima): AAAA-MM-DD [HH:MM[:SS]]")
    parser.add_argument("--hasta", required=True, help="Fin inclusive (hora de Lima): AAAA-MM-DD [HH:MM[:SS]]")
    parser.add_argument("--codigo", help="Limitar a un punto, p. ej. PROTO-UTP")
    parser.add_argument("--incluir-rutas-iniciadas", action="store_true",
                        help="Borrar también rutas en_proceso o completado")
    modo = parser.add_mutually_exclusive_group()
    modo.add_argument("--dry-run", action="store_true", help="Solo mostrar (es lo predeterminado)")
    modo.add_argument("--ejecutar", action="store_true", help="Borrar de verdad (pide confirmación)")
    parser.add_argument("--si", action="store_true", help="Con --ejecutar, no pedir confirmación")
    args = parser.parse_args(argv)

    if engine is None:
        from app.database import engine

    try:
        filtro = crear_filtro(args.desde, args.hasta, args.codigo, args.incluir_rutas_iniciadas)
        vista = limpiar(engine, filtro, ejecutar=False)
    except FiltroInvalido as error:
        print(f"ERROR: {error}")
        return 1

    alcance = f"punto {filtro.codigo}" if filtro.codigo else "TODOS los puntos (sin --codigo)"
    print(f"Rango (hora de Lima): {filtro.desde:%Y-%m-%d %H:%M:%S} a {filtro.hasta:%Y-%m-%d %H:%M:%S} "
          f"(fin exclusivo) | {alcance} | rutas iniciadas: "
          f"{'sí' if filtro.incluir_rutas_iniciadas else 'no'}")
    _imprimir(vista, "Vista previa (no se borró nada):")
    if not args.ejecutar:
        print("Para borrar de verdad agrega --ejecutar.")
        return 0
    if not any(vista.values()):
        print("Nada que borrar.")
        return 0
    if not args.si and preguntar("¿Borrar estas filas? Escribe 'si' para confirmar: ").strip().lower() != "si":
        print("Cancelado: no se borró nada.")
        return 0

    _imprimir(limpiar(engine, filtro, ejecutar=True), "Borrado. Filas afectadas por tabla:")
    return 0


if __name__ == "__main__":
    sys.exit(main())
