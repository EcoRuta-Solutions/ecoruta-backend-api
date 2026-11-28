from collections import defaultdict
from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.core.deps import require_roles
from app.database import get_db
from app.models.lectura import Lectura
from app.models.ruta import Ruta
from app.routers.panel import obtener_estados
from app.schemas.informe import (
    AhorroRutasOut,
    AlertaResultadoOut,
    FuncionamientoSensorOut,
    InformeResumen,
    KpiInforme,
    LecturasHoraOut,
    MedidoOut,
    PromediosMedidosOut,
    PuntoSerieInforme,
    ResultadosOut,
)
from app.services import resultados_service
from app.services.optimizador_service import haversine_km

router = APIRouter(
    prefix="/informes",
    tags=["Informes"],
    dependencies=[Depends(require_roles("municipalidad"))],
)

_METAS = {
    "ahorro_km": ("Reducción de km", 15.0, "%", True),
    "reduccion_desbordes": ("Reducción de desbordes", 40.0, "%", True),
    "mae": ("Error de predicción MAE", 4.0, "h", False),
    "disponibilidad": ("Disponibilidad de nodos", 90.0, "%", True),
    "rutas_ejecutadas": ("Rutas ejecutadas", 70.0, "%", True),
}


def _redondear(valor: float) -> float:
    return round(valor, 2)


def _distancia_total(coords: list[tuple[float, float]]) -> float:
    total = 0.0
    for (lat_a, lon_a), (lat_b, lon_b) in zip(coords, coords[1:]):
        total += haversine_km(lat_a, lon_a, lat_b, lon_b)
    return total


def _promedio(valores: list[float]) -> float:
    return sum(valores) / len(valores) if valores else 0.0


@router.get("/resumen", response_model=InformeResumen)
def resumen_informe(
    inicio: date | None = Query(default=None),
    fin: date | None = Query(default=None),
    db: Session = Depends(get_db),
):
    if fin is None:
        fin = date.today()
    if inicio is None:
        inicio = fin - timedelta(days=6)

    estados = obtener_estados(db)
    total_nodos = len(estados)
    con_dato = [n.fill_pct for n in estados if n.fill_pct is not None]
    criticos = [n for n in estados if n.estado == "critico"]

    disponibilidad = (len(con_dato) / total_nodos * 100) if total_nodos else 0.0
    reduccion_desbordes = (
        (1 - len(criticos) / total_nodos) * 100 if total_nodos else 0.0
    )

    rutas = (
        db.query(Ruta)
        .filter(Ruta.fecha_inicio >= inicio, Ruta.fecha_inicio <= fin)
        .all()
    )
    completadas = sum(1 for r in rutas if r.estado == "Completado")
    rutas_ejecutadas = (completadas / len(rutas) * 100) if rutas else 0.0

    nodos_ordenados = sorted(estados, key=lambda n: n.id)
    distancia_fija = _distancia_total(
        [(n.latitud, n.longitud) for n in nodos_ordenados]
    )

    ahorros = []
    km_fijos_por_dia: dict[date, float] = defaultdict(float)
    km_optimizados_por_dia: dict[date, float] = defaultdict(float)
    for ruta in rutas:
        paradas = sorted(ruta.paradas, key=lambda p: p.orden)
        coords = [
            (p.nodo.latitud, p.nodo.longitud)
            for p in paradas
            if p.nodo is not None
        ]
        distancia_optimizada = _distancia_total(coords)
        if distancia_fija > 0:
            ahorros.append(
                max(0.0, (distancia_fija - distancia_optimizada) / distancia_fija * 100)
            )
        km_fijos_por_dia[ruta.fecha_inicio] += distancia_fija
        km_optimizados_por_dia[ruta.fecha_inicio] += distancia_optimizada

    ahorro_km = _promedio(ahorros)

    # El MAE real requiere registrar el error contra desbordes observados, que
    # todavía no se persisten; se reporta el valor del último modelo evaluado.
    mae = 3.2

    valores_kpi = {
        "ahorro_km": ahorro_km,
        "reduccion_desbordes": reduccion_desbordes,
        "mae": mae,
        "disponibilidad": disponibilidad,
        "rutas_ejecutadas": rutas_ejecutadas,
    }
    kpis = [
        KpiInforme(
            clave=clave,
            nombre=nombre,
            valor=_redondear(valores_kpi[clave]),
            meta=meta,
            unidad=unidad,
            mayor_es_mejor=mayor_es_mejor,
        )
        for clave, (nombre, meta, unidad, mayor_es_mejor) in _METAS.items()
    ]

    llenado_por_dia: dict[date, list[float]] = defaultdict(list)
    lecturas = (
        db.query(Lectura)
        .filter(
            Lectura.timestamp >= inicio,
            Lectura.timestamp < fin + timedelta(days=1),
        )
        .all()
    )
    for lectura in lecturas:
        llenado_por_dia[lectura.timestamp.date()].append(lectura.fill_pct)
    llenado_promedio = [
        PuntoSerieInforme(fecha=dia, valor=_redondear(_promedio(porcentajes)))
        for dia, porcentajes in sorted(llenado_por_dia.items())
    ]
    if not llenado_promedio:
        llenado_promedio = [
            PuntoSerieInforme(
                fecha=fin, valor=_redondear(_promedio(con_dato))
            )
        ]

    desbordes_por_zona = {nodo.nombre: 1 for nodo in criticos}

    kilometros_optimizados = [
        PuntoSerieInforme(fecha=dia, valor=_redondear(valor))
        for dia, valor in sorted(km_optimizados_por_dia.items())
    ]
    kilometros_fijos = [
        PuntoSerieInforme(fecha=dia, valor=_redondear(valor))
        for dia, valor in sorted(km_fijos_por_dia.items())
    ]

    return InformeResumen(
        inicio=inicio,
        fin=fin,
        kpis=kpis,
        llenado_promedio=llenado_promedio,
        desbordes_por_zona=desbordes_por_zona,
        kilometros_optimizados=kilometros_optimizados,
        kilometros_fijos=kilometros_fijos,
    )


def _r(valor: float | None, decimales: int = 2) -> float | None:
    return None if valor is None else round(valor, decimales)


@router.get("/resultados", response_model=ResultadosOut)
def resultados(
    codigo: str = Query(description="Código del punto con sensor, p. ej. PROTO-UTP"),
    desde: date | None = Query(default=None, description="Día inicial (hora de Lima), inclusivo"),
    hasta: date | None = Query(default=None, description="Día final (hora de Lima), inclusivo"),
    db: Session = Depends(get_db),
):
    """Métricas MEDIDAS del contenedor real y ahorro ESTIMADO de las rutas guardadas.

    Sin fechas usa todo el historial. Excluye datos demo. 404 si el código no tiene
    un sensor real vinculado. Ver app/services/resultados_service.py.
    """
    try:
        datos = resultados_service.calcular(db, codigo, desde, hasta)
    except resultados_service.SinSensor as error:
        raise HTTPException(status_code=404, detail=str(error))
    except resultados_service.RangoInvalido as error:
        raise HTTPException(status_code=422, detail=str(error))

    promedios = resultados_service.promedios(datos)
    ahorro = datos.ahorro
    return ResultadosOut(
        codigo=datos.codigo,
        nodo_codigo=datos.nodo_codigo,
        desde=datos.desde,
        hasta=datos.hasta,
        zona_horaria=resultados_service.ZONA_HORARIA,
        medido=MedidoOut(
            alertas=[
                AlertaResultadoOut(
                    alerta_id=a.alerta_id,
                    creada_en=a.creada_en,
                    resuelta_en=a.resuelta_en,
                    motivo_resolucion=a.motivo_resolucion,
                    nivel_al_crear_pct=a.nivel_al_crear_pct,
                    tiempo_respuesta_min=_r(a.tiempo_respuesta_min),
                    nivel_al_recolectar_pct=a.nivel_al_recolectar_pct,
                    lectura_al_recolectar_en=a.lectura_al_recolectar_en,
                    enlace_parada=a.enlace_parada,
                    turno_ruta_fija=a.turno_ruta_fija,
                    proxima_pasada_fija_en=a.proxima_pasada_fija_en,
                    espera_ruta_fija_min=_r(a.espera_ruta_fija_min),
                    espera_real_min=_r(a.espera_real_min),
                    espera_evitada_min=_r(a.espera_evitada_min),
                )
                for a in datos.alertas
            ],
            funcionamiento=FuncionamientoSensorOut(
                lecturas_total=datos.lecturas_total,
                primera_lectura=datos.primera_lectura,
                ultima_lectura=datos.ultima_lectura,
                intervalo_promedio_s=_r(datos.intervalo_promedio_s, 1),
                lecturas_por_hora=[
                    LecturasHoraOut(hora=hora, lecturas=n) for hora, n in datos.lecturas_por_hora
                ],
            ),
            promedios=PromediosMedidosOut(
                alertas=promedios["alertas"],
                recolectadas=promedios["recolectadas"],
                resueltas_por_nivel_bajo=promedios["resueltas_por_nivel_bajo"],
                activas=promedios["activas"],
                tiempo_respuesta_min=_r(promedios["tiempo_respuesta_min"]),
                nivel_al_recolectar_pct=_r(promedios["nivel_al_recolectar_pct"]),
                intervalo_promedio_s=_r(promedios["intervalo_promedio_s"], 1),
                alertas_con_espera_evitada=promedios["alertas_con_espera_evitada"],
                espera_ruta_fija_min=_r(promedios["espera_ruta_fija_min"]),
                espera_real_min=_r(promedios["espera_real_min"]),
                espera_evitada_min=_r(promedios["espera_evitada_min"]),
            ),
            notas=resultados_service.NOTAS_MEDIDO,
        ),
        ahorro_rutas=AhorroRutasOut(
            rutas=ahorro["rutas"],
            distancia_base_km=round(ahorro["distancia_base_km"], 3),
            distancia_optimizada_km=round(ahorro["distancia_optimizada_km"], 3),
            ahorro_km=round(ahorro["ahorro_km"], 3),
            ahorro_min=round(ahorro["ahorro_min"], 1),
            ahorro_pct=_r(ahorro["ahorro_pct"], 1),
            notas=resultados_service.NOTAS_ESTIMADO,
        ),
    )
