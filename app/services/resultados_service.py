"""Resultados del piloto para la municipalidad (GET /informes/resultados).

- Espera evitada (por alerta recolectada): espera real MEDIDA (creación ->
  recolectado) frente a la espera SUPUESTA hasta la próxima pasada de la ruta fija,
  tomada del horario de zonas_ruta del turno de la ruta que recolectó (ver
  _parada_de_la_recoleccion y proxima_pasada_fija).
- MEDIDO: datos del contenedor real con sensor (p. ej. PROTO-UTP), salidos de sus
  lecturas y alertas: tiempo de respuesta (alerta creada -> recolectado), nivel al
  recolectar (última lectura con hora <= la de recolección) y funcionamiento del
  sensor (lecturas por hora, primera/última e intervalo promedio).
- ESTIMADO: ahorro acumulado de las rutas guardadas por POST /rutas/generar-mia
  frente a la ruta base de referencia (no es la ruta real de la municipalidad).

Se excluyen los datos demo: nodos, rutas y camiones con es_demo.
Las fechas `desde`/`hasta` son días en hora de Lima (America/Lima), inclusivos.
"""

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.alerta import TIPO_CONTENEDOR_LLENO, Alerta
from app.models.camion import Camion
from app.models.lectura import Lectura
from app.models.nodo import Nodo
from app.models.punto_critico import PuntoCritico
from app.core.turnos import Turno, normalizar_turno
from app.models.ruta import Parada, Ruta
from app.models.zona_ruta import ZonaRuta
from app.services.alertas_service import MOTIVO_NIVEL_BAJO, MOTIVO_RECOLECTADO

ZONA_HORARIA = "America/Lima"
LIMA = ZoneInfo(ZONA_HORARIA)
# Margen para enlazar alerta.resuelta_en con paradas.recolectado_en (se escriben juntas).
MARGEN_ENLACE_S = 5
ENLACE_RECOLECTADO_EN = "recolectado_en"
ENLACE_FECHA_RUTA = "fecha_ruta"  # respaldo para paradas sin recolectado_en (antiguas)

NOTAS_MEDIDO = [
    "Datos medidos del contenedor real: lecturas del sensor y alertas registradas.",
    "tiempo_respuesta_min: desde que se creó la alerta hasta que el conductor marcó el punto "
    "como recolectado. Las alertas cerradas porque el nivel bajó (sin recolección) no tienen "
    "tiempo de respuesta.",
    "nivel_al_recolectar_pct: la última lectura del sensor con hora menor o igual a la de "
    "recolección.",
    "Detección: la alerta se crea al procesar la lectura que cruza el umbral de lleno, así que "
    "el retraso de detección queda acotado por intervalo_promedio_s (cada cuánto llega una "
    "lectura del sensor).",
    "espera_real_min: MEDIDA, igual a tiempo_respuesta_min (creación de la alerta -> recolectado).",
    "proxima_pasada_fija_en: según el horario de inicio del turno (zonas_ruta). Se toma una "
    "pasada diaria a la hora de inicio (hora de Lima) del tramo 1 más temprano del turno de la "
    "ruta que recolectó; el contenedor no tiene zona asignada.",
    "espera_ruta_fija_min: desde la creación de la alerta hasta proxima_pasada_fija_en.",
    "La ruta fija llegaría al punto después de su hora de inicio, así que espera_evitada_min está "
    "subestimada (a favor de la ruta fija). Un valor negativo se muestra tal cual.",
    "Sin horario en zonas_ruta para el turno (p. ej. tarde) o sin parada enlazada: las esperas "
    "quedan en null.",
    "Enlace alerta -> parada (enlace_parada): 'recolectado_en' si la parada guardó la hora de "
    f"recolección y coincide con resuelta_en (±{MARGEN_ENLACE_S} s); 'fecha_ruta' es el respaldo "
    "para recolecciones antiguas sin esa hora: una única parada recolectada del punto en una "
    "ruta del mismo día (hora de Lima) que resuelta_en.",
    "Horas en hora de Lima; lecturas_por_hora incluye las horas sin lecturas entre la primera "
    "y la última (0 = el sensor no envió datos).",
]
NOTAS_ESTIMADO = [
    "Estimado sobre el mapa, no medido: suma de las rutas guardadas por POST /rutas/generar-mia "
    "(todas las rutas no demo con comparación, no solo las de este contenedor).",
    "La ruta base de referencia no es la ruta real de la municipalidad: no tenemos esas rutas.",
    "Las rutas guardadas antes de la comparación no tienen estos datos y no se cuentan.",
]


class SinSensor(Exception):
    pass


class RangoInvalido(Exception):
    pass


@dataclass
class AlertaResultado:
    alerta_id: int
    creada_en: datetime
    resuelta_en: datetime | None
    motivo_resolucion: str | None
    nivel_al_crear_pct: float | None
    tiempo_respuesta_min: float | None = None
    nivel_al_recolectar_pct: float | None = None
    lectura_al_recolectar_en: datetime | None = None
    enlace_parada: str | None = None
    turno_ruta_fija: str | None = None
    proxima_pasada_fija_en: datetime | None = None
    espera_ruta_fija_min: float | None = None
    espera_real_min: float | None = None
    espera_evitada_min: float | None = None


@dataclass
class Resultados:
    codigo: str
    nodo_codigo: str
    desde: date | None
    hasta: date | None
    alertas: list[AlertaResultado] = field(default_factory=list)
    lecturas_total: int = 0
    primera_lectura: datetime | None = None
    ultima_lectura: datetime | None = None
    intervalo_promedio_s: float | None = None
    lecturas_por_hora: list[tuple[datetime, int]] = field(default_factory=list)
    ahorro: dict = field(default_factory=dict)


def _limites(desde: date | None, hasta: date | None) -> tuple[datetime | None, datetime | None]:
    if desde and hasta and desde > hasta:
        raise RangoInvalido("'desde' no puede ser posterior a 'hasta'")
    inicio = datetime.combine(desde, time.min, tzinfo=LIMA) if desde else None
    fin = datetime.combine(hasta + timedelta(days=1), time.min, tzinfo=LIMA) if hasta else None
    return inicio, fin


def _en_rango(columna, inicio, fin):
    condiciones = []
    if inicio is not None:
        condiciones.append(columna >= inicio)
    if fin is not None:
        condiciones.append(columna < fin)
    return condiciones


def _promedio(valores: list[float]) -> float | None:
    return sum(valores) / len(valores) if valores else None


def proxima_pasada_fija(creada_en: datetime, hora_inicio: time) -> datetime:
    """Primera vez que llega `hora_inicio` (hora de Lima) estrictamente después de `creada_en`."""
    local = creada_en.astimezone(LIMA)
    pasada = datetime.combine(local.date(), hora_inicio, tzinfo=LIMA)
    if pasada <= local:
        pasada += timedelta(days=1)
    return pasada


def _parada_de_la_recoleccion(db: Session, punto_id: int, resuelta_en: datetime):
    """(parada, ruta, camion, enlace) de la recolección que cerró la alerta, o None."""
    base = (
        db.query(Parada, Ruta, Camion)
        .join(Ruta, Ruta.id == Parada.ruta_id)
        .join(Camion, Camion.id == Ruta.camion_id)
        .filter(
            Parada.punto_critico_id == punto_id,
            Parada.recolectado.is_(True),
            Ruta.es_demo.is_(False),
            Camion.es_demo.is_(False),
        )
    )
    margen = timedelta(seconds=MARGEN_ENLACE_S)
    candidatas = base.filter(
        Parada.recolectado_en.between(resuelta_en - margen, resuelta_en + margen)
    ).all()
    if candidatas:
        parada, ruta, camion = min(
            candidatas, key=lambda fila: (abs(fila[0].recolectado_en - resuelta_en), fila[0].id)
        )
        return parada, ruta, camion, ENLACE_RECOLECTADO_EN

    # Respaldo (recolecciones antiguas sin hora): única parada del mismo día local.
    dia = resuelta_en.astimezone(LIMA).date()
    del_dia = base.filter(Parada.recolectado_en.is_(None), Ruta.fecha_inicio == dia).all()
    if len(del_dia) == 1:
        parada, ruta, camion = del_dia[0]
        return parada, ruta, camion, ENLACE_FECHA_RUTA
    return None  # sin parada o ambigua: no se adivina


def _inicio_ruta_fija(db: Session, turno: Turno, cache: dict) -> time | None:
    """Inicio más temprano del tramo 1 de zonas_ruta para el turno; None si no hay horario."""
    if turno not in cache:
        cache[turno] = db.scalar(
            select(func.min(ZonaRuta.recojo_inicio)).where(
                ZonaRuta.turno == turno.value, ZonaRuta.tramo == 1
            )
        )
    return cache[turno]


def _esperas(db: Session, punto_id: int, alerta: Alerta, fila: AlertaResultado, cache: dict) -> None:
    enlace = _parada_de_la_recoleccion(db, punto_id, alerta.resuelta_en)
    if enlace is None:
        return
    _, ruta, camion, fila.enlace_parada = enlace
    turno = normalizar_turno(ruta.turno) or normalizar_turno(camion.turno)
    if turno is None:
        return
    fila.turno_ruta_fija = turno.value
    hora = _inicio_ruta_fija(db, turno, cache)
    if hora is None:
        return  # p. ej. turno tarde: zonas_ruta no tiene horario
    fila.proxima_pasada_fija_en = proxima_pasada_fija(alerta.creada_en, hora)
    fila.espera_ruta_fija_min = (
        fila.proxima_pasada_fija_en - alerta.creada_en
    ).total_seconds() / 60
    fila.espera_real_min = fila.tiempo_respuesta_min
    fila.espera_evitada_min = fila.espera_ruta_fija_min - fila.espera_real_min


def calcular(
    db: Session, codigo: str, desde: date | None = None, hasta: date | None = None
) -> Resultados:
    inicio, fin = _limites(desde, hasta)

    codigo = codigo.strip().upper()
    punto = db.query(PuntoCritico).filter(PuntoCritico.codigo_unico == codigo).first()
    nodo = db.get(Nodo, punto.nodo_id) if punto is not None and punto.nodo_id else None
    if nodo is None or nodo.es_demo:
        raise SinSensor(f"El punto {codigo} no existe o no tiene un sensor real vinculado.")

    resultado = Resultados(codigo=punto.codigo_unico, nodo_codigo=nodo.codigo, desde=desde, hasta=hasta)

    # --- Alertas del contenedor ---------------------------------------------------------
    alertas = (
        db.query(Alerta)
        .filter(
            Alerta.punto_critico_id == punto.id,
            Alerta.tipo == TIPO_CONTENEDOR_LLENO,
            *_en_rango(Alerta.creada_en, inicio, fin),
        )
        .order_by(Alerta.creada_en, Alerta.id)
        .all()
    )
    horarios: dict = {}
    for alerta in alertas:
        fila = AlertaResultado(
            alerta_id=alerta.id,
            creada_en=alerta.creada_en,
            resuelta_en=alerta.resuelta_en,
            motivo_resolucion=alerta.motivo_resolucion,
            nivel_al_crear_pct=alerta.nivel_pct,
        )
        if alerta.motivo_resolucion == MOTIVO_RECOLECTADO and alerta.resuelta_en is not None:
            fila.tiempo_respuesta_min = (
                alerta.resuelta_en - alerta.creada_en
            ).total_seconds() / 60
            ultima = (
                db.query(Lectura)
                .filter(Lectura.nodo_id == nodo.id, Lectura.timestamp <= alerta.resuelta_en)
                .order_by(Lectura.timestamp.desc(), Lectura.id.desc())
                .first()
            )
            if ultima is not None:
                fila.nivel_al_recolectar_pct = ultima.fill_pct
                fila.lectura_al_recolectar_en = ultima.timestamp
            _esperas(db, punto.id, alerta, fila, horarios)
        resultado.alertas.append(fila)

    # --- Funcionamiento del sensor -------------------------------------------------------
    filtro_lecturas = [Lectura.nodo_id == nodo.id, *_en_rango(Lectura.timestamp, inicio, fin)]
    total, primera, ultima = db.execute(
        select(func.count(Lectura.id), func.min(Lectura.timestamp), func.max(Lectura.timestamp))
        .where(*filtro_lecturas)
    ).one()
    resultado.lecturas_total = total
    resultado.primera_lectura = primera
    resultado.ultima_lectura = ultima
    if total >= 2:
        resultado.intervalo_promedio_s = (ultima - primera).total_seconds() / (total - 1)

    hora_local = func.date_trunc("hour", func.timezone(ZONA_HORARIA, Lectura.timestamp))
    por_hora = {
        hora: cantidad
        for hora, cantidad in db.execute(
            select(hora_local, func.count(Lectura.id))
            .where(*filtro_lecturas)
            .group_by(hora_local)
        )
    }
    if por_hora:
        hora, ultima_hora = min(por_hora), max(por_hora)
        while hora <= ultima_hora:  # incluye las horas sin lecturas (0)
            resultado.lecturas_por_hora.append((hora.replace(tzinfo=LIMA), por_hora.get(hora, 0)))
            hora += timedelta(hours=1)

    # --- Ahorro estimado de las rutas guardadas -----------------------------------------
    filtro_rutas = [
        Ruta.es_demo.is_(False),
        Camion.es_demo.is_(False),
        Ruta.ahorro_km.is_not(None),
        Ruta.distancia_ruta_base_km.is_not(None),
    ]
    if desde is not None:
        filtro_rutas.append(Ruta.fecha_inicio >= desde)
    if hasta is not None:
        filtro_rutas.append(Ruta.fecha_inicio <= hasta)
    rutas, base_km, ahorro_km, ahorro_min = db.execute(
        select(
            func.count(Ruta.id),
            func.coalesce(func.sum(Ruta.distancia_ruta_base_km), 0.0),
            func.coalesce(func.sum(Ruta.ahorro_km), 0.0),
            func.coalesce(func.sum(Ruta.ahorro_min), 0.0),
        )
        .join(Camion, Camion.id == Ruta.camion_id)
        .where(*filtro_rutas)
    ).one()
    resultado.ahorro = {
        "rutas": rutas,
        "distancia_base_km": base_km,
        "distancia_optimizada_km": base_km - ahorro_km,
        "ahorro_km": ahorro_km,
        "ahorro_min": ahorro_min,
        "ahorro_pct": ahorro_km / base_km * 100 if base_km > 0 else None,
    }
    return resultado


# --- Espera de las alertas activas (GET /rutas/comparacion-mia) ---------------------------

NOTAS_ESPERA_ACTIVA = [
    "Solo puntos con sensor real (no demo) y una alerta de contenedor lleno activa.",
    "proxima_pasada_fija_en: según el horario de inicio del turno (zonas_ruta). Se toma una "
    "pasada diaria a la hora de inicio (hora de Lima) del tramo 1 más temprano del turno del "
    "camión del conductor, la siguiente después de alerta_creada_en; el contenedor no tiene "
    "zona asignada.",
    "Si el turno no tiene horario en zonas_ruta (p. ej. tarde), proxima_pasada_fija_en y "
    "espera_ruta_fija_min quedan en null.",
    "espera_hasta_ahora_min: desde la creación de la alerta hasta el momento de la consulta.",
]


@dataclass
class EsperaActiva:
    codigo: str
    alerta_creada_en: datetime
    proxima_pasada_fija_en: datetime | None
    espera_ruta_fija_min: float | None
    espera_hasta_ahora_min: float


def esperas_alertas_activas(
    db: Session, punto_ids: list[int], turno: Turno, ahora: datetime
) -> tuple[time | None, list[EsperaActiva]]:
    """(hora de inicio de la ruta fija del turno, esperas de los puntos con alerta de sensor activa).

    Misma regla de pasada fija que /informes/resultados (proxima_pasada_fija).
    """
    if not punto_ids:
        return None, []
    filas = (
        db.query(Alerta, PuntoCritico.codigo_unico)
        .join(PuntoCritico, PuntoCritico.id == Alerta.punto_critico_id)
        .join(Nodo, Nodo.id == PuntoCritico.nodo_id)  # solo puntos con sensor
        .filter(
            Alerta.punto_critico_id.in_(punto_ids),
            Alerta.tipo == TIPO_CONTENEDOR_LLENO,
            Alerta.activa.is_(True),
            Nodo.es_demo.is_(False),
        )
        .order_by(Alerta.creada_en, Alerta.id)
        .all()
    )
    hora = _inicio_ruta_fija(db, turno, {})
    esperas = []
    for alerta, codigo in filas:
        pasada = proxima_pasada_fija(alerta.creada_en, hora) if hora is not None else None
        esperas.append(
            EsperaActiva(
                codigo=codigo,
                alerta_creada_en=alerta.creada_en,
                proxima_pasada_fija_en=pasada,
                espera_ruta_fija_min=(
                    (pasada - alerta.creada_en).total_seconds() / 60 if pasada is not None else None
                ),
                espera_hasta_ahora_min=(ahora - alerta.creada_en).total_seconds() / 60,
            )
        )
    return hora, esperas


def promedios(resultado: Resultados) -> dict:
    recolectadas = [a for a in resultado.alertas if a.tiempo_respuesta_min is not None]
    con_espera = [a for a in recolectadas if a.espera_evitada_min is not None]
    return {
        "alertas": len(resultado.alertas),
        "recolectadas": len(recolectadas),
        "resueltas_por_nivel_bajo": sum(
            1 for a in resultado.alertas if a.motivo_resolucion == MOTIVO_NIVEL_BAJO
        ),
        "activas": sum(1 for a in resultado.alertas if a.resuelta_en is None),
        "tiempo_respuesta_min": _promedio([a.tiempo_respuesta_min for a in recolectadas]),
        "nivel_al_recolectar_pct": _promedio(
            [a.nivel_al_recolectar_pct for a in recolectadas if a.nivel_al_recolectar_pct is not None]
        ),
        "intervalo_promedio_s": resultado.intervalo_promedio_s,
        # Mismo conjunto para las tres: evitada = fija - real también en promedio.
        "alertas_con_espera_evitada": len(con_espera),
        "espera_ruta_fija_min": _promedio([a.espera_ruta_fija_min for a in con_espera]),
        "espera_real_min": _promedio([a.espera_real_min for a in con_espera]),
        "espera_evitada_min": _promedio([a.espera_evitada_min for a in con_espera]),
    }
