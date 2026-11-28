"""Comparación ESTIMADA: ruta base de referencia vs ruta optimizada.

RUTA BASE DE REFERENCIA: no tenemos las rutas reales de la municipalidad, así que
se simula un recorrido "de memoria" razonable (no uno absurdo que infle el ahorro):
vecino más cercano sobre la misma matriz de distancias del optimizador, con los
MISMOS puntos que la ruta optimizada. Así el ahorro sale solo del orden de visita
y no depende del estado de los puntos sin sensor (no hay "paradas evitadas").

Comparación justa: las dos rutas salen del MISMO punto. La ruta de generar-mia no
tiene inicio fijo (OR-Tools elige dónde empezar), así que aquí se fija el inicio
para las dos en el punto con el id más bajo (orden del listado oficial) y la
optimizada se recalcula con ese inicio. La ruta que guarda generar-mia no cambia.

Tiempo de cada ruta: las mismas reglas del optimizador
(distancia / OPTIMIZADOR_VELOCIDAD_KMH + paradas × OPTIMIZADOR_MINUTOS_POR_PARADA).
Como las dos tienen las mismas paradas, el ahorro en minutos sale solo de los km.
"""

from dataclasses import dataclass
from typing import Sequence

from app import config
from app.services.optimizador_service import (
    distancia_camino_km,
    limite_tiempo_escalado,
    ordenar_desde_inicio,
    vecino_mas_cercano,
)

TIPO_ESTIMADO = "estimado"
DESCRIPCION_RUTA_BASE = (
    "Ruta base de referencia: vecino más cercano desde el punto de inicio, con los "
    "mismos puntos. No es la ruta real de la municipalidad (no la tenemos)."
)
DESCRIPCION_RUTA_OPTIMIZADA = (
    "Ruta optimizada con OR-Tools desde el mismo punto de inicio que la ruta base."
)
CRITERIO_INICIO = "Punto con el id más bajo (orden del listado oficial), igual para las dos rutas."
NOTAS = [
    "Comparación estimada sobre el mapa: no son recorridos medidos con GPS.",
    "La ruta base de referencia no es la ruta real de la municipalidad: no tenemos esas rutas.",
    "Las dos rutas visitan los mismos puntos y salen del mismo punto: el ahorro sale solo del orden de visita.",
    "El ahorro en minutos sale de los km (misma velocidad media y mismas paradas en las dos rutas).",
    "En generar-mia, la ruta guardada no tiene inicio fijo (OR-Tools elige dónde empezar), "
    "por eso su distancia puede ser algo menor que la de la ruta optimizada de esta comparación.",
    "Un ahorro negativo se muestra tal cual.",
]


def duracion_min(distancia_km: float, paradas: int) -> float:
    return (
        distancia_km / config.OPTIMIZADOR_VELOCIDAD_KMH * 60
        + paradas * config.OPTIMIZADOR_MINUTOS_POR_PARADA
    )


@dataclass
class Recorrido:
    orden: list[int]
    distancia_km: float
    duracion_min: float


@dataclass
class Comparacion:
    inicio: int
    ruta_fija: Recorrido
    ruta_optimizada: Recorrido

    @property
    def ahorro_km(self) -> float:
        return self.ruta_fija.distancia_km - self.ruta_optimizada.distancia_km

    @property
    def ahorro_min(self) -> float:
        return self.ruta_fija.duracion_min - self.ruta_optimizada.duracion_min

    @property
    def ahorro_pct(self) -> float | None:
        """% sobre la distancia de la ruta base; None si la base mide 0 km (un solo punto)."""
        if self.ruta_fija.distancia_km <= 0:
            return None
        return self.ahorro_km / self.ruta_fija.distancia_km * 100


def _recorrido(matriz_km: Sequence[Sequence[float]], orden: list[int]) -> Recorrido:
    distancia = distancia_camino_km(matriz_km, orden)
    return Recorrido(orden, distancia, duracion_min(distancia, len(orden)))


def ruta_base_referencia(matriz_km: Sequence[Sequence[float]], inicio: int = 0) -> Recorrido:
    """Ruta base de referencia (determinista): vecino más cercano desde `inicio`."""
    return _recorrido(matriz_km, vecino_mas_cercano(matriz_km, inicio))


def comparar(
    matriz_km: Sequence[Sequence[float]],
    inicio: int = 0,
    tiempo_maximo_segundos: float | None = None,
) -> Comparacion:
    """Ruta base de referencia vs optimizada, las dos desde `inicio` y con los mismos puntos.

    Lanza ValueError / RuntimeError como el optimizador.
    """
    # Por defecto, el límite escalado con el número de puntos (tope OPTIMIZADOR_TIEMPO_MAX_S).
    tiempo = tiempo_maximo_segundos or limite_tiempo_escalado(
        len(matriz_km), config.OPTIMIZADOR_TIEMPO_MAX_S
    )
    return Comparacion(
        inicio=inicio,
        ruta_fija=ruta_base_referencia(matriz_km, inicio),
        ruta_optimizada=_recorrido(matriz_km, ordenar_desde_inicio(matriz_km, inicio, tiempo)),
    )
