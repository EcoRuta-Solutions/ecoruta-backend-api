from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field


class KpiInforme(BaseModel):
    clave: str
    nombre: str
    valor: float
    meta: float
    unidad: str
    mayor_es_mejor: bool


class PuntoSerieInforme(BaseModel):
    fecha: date
    valor: float


class InformeResumen(BaseModel):
    inicio: date
    fin: date
    kpis: list[KpiInforme]
    llenado_promedio: list[PuntoSerieInforme]
    desbordes_por_zona: dict[str, int]
    kilometros_optimizados: list[PuntoSerieInforme]
    kilometros_fijos: list[PuntoSerieInforme]


# --- GET /informes/resultados ------------------------------------------------------------


class AlertaResultadoOut(BaseModel):
    alerta_id: int
    creada_en: datetime
    resuelta_en: datetime | None
    motivo_resolucion: str | None = Field(description="recolectado | nivel_bajo | null (activa)")
    nivel_al_crear_pct: float | None
    tiempo_respuesta_min: float | None = Field(
        description="Creación -> recolectado; null si no se cerró por recolección"
    )
    nivel_al_recolectar_pct: float | None = Field(
        description="Última lectura con hora <= la de recolección"
    )
    lectura_al_recolectar_en: datetime | None
    enlace_parada: str | None = Field(
        default=None, description="recolectado_en | fecha_ruta (respaldo) | null si no se enlazó"
    )
    turno_ruta_fija: str | None = Field(default=None, description="Turno de la ruta que recolectó")
    proxima_pasada_fija_en: datetime | None = Field(
        default=None, description="SUPUESTO: próxima hora de inicio del turno según zonas_ruta"
    )
    espera_ruta_fija_min: float | None = None
    espera_real_min: float | None = Field(default=None, description="MEDIDA (= tiempo_respuesta_min)")
    espera_evitada_min: float | None = Field(
        default=None, description="espera_ruta_fija_min - espera_real_min (negativo tal cual)"
    )


class LecturasHoraOut(BaseModel):
    hora: datetime
    lecturas: int


class FuncionamientoSensorOut(BaseModel):
    lecturas_total: int
    primera_lectura: datetime | None
    ultima_lectura: datetime | None
    intervalo_promedio_s: float | None = Field(
        description="Acota el retraso de detección: cada cuánto llega una lectura"
    )
    lecturas_por_hora: list[LecturasHoraOut]


class PromediosMedidosOut(BaseModel):
    tipo: Literal["medido"] = "medido"
    alertas: int
    recolectadas: int
    resueltas_por_nivel_bajo: int
    activas: int
    tiempo_respuesta_min: float | None
    nivel_al_recolectar_pct: float | None
    intervalo_promedio_s: float | None
    alertas_con_espera_evitada: int = 0
    espera_ruta_fija_min: float | None = None
    espera_real_min: float | None = None
    espera_evitada_min: float | None = None


class MedidoOut(BaseModel):
    tipo: Literal["medido"] = "medido"
    alertas: list[AlertaResultadoOut]
    funcionamiento: FuncionamientoSensorOut
    promedios: PromediosMedidosOut
    notas: list[str]


class AhorroRutasOut(BaseModel):
    tipo: Literal["estimado"] = "estimado"
    rutas: int
    distancia_base_km: float
    distancia_optimizada_km: float
    ahorro_km: float
    ahorro_min: float
    ahorro_pct: float | None
    notas: list[str]


class ResultadosOut(BaseModel):
    codigo: str
    nodo_codigo: str
    desde: date | None
    hasta: date | None
    zona_horaria: str
    medido: MedidoOut
    ahorro_rutas: AhorroRutasOut
