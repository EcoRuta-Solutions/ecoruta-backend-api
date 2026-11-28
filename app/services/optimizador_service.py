from __future__ import annotations

import math
from collections import deque
from typing import Any, Sequence

from ortools.constraint_solver import pywrapcp, routing_enums_pb2


# Radio medio de la Tierra en kilómetros.
RADIO_TIERRA_KM = 6371.0088

# OR-Tools trabaja mejor con costos enteros.
METROS_POR_KILOMETRO = 1000


def haversine_km(
    latitud_origen: float,
    longitud_origen: float,
    latitud_destino: float,
    longitud_destino: float,
) -> float:
    """
    Calcula la distancia en línea recta entre dos coordenadas GPS
    utilizando la fórmula de Haversine.

    Retorna la distancia en kilómetros.
    """
    lat1 = math.radians(latitud_origen)
    lon1 = math.radians(longitud_origen)
    lat2 = math.radians(latitud_destino)
    lon2 = math.radians(longitud_destino)

    delta_lat = lat2 - lat1
    delta_lon = lon2 - lon1

    a = (
        math.sin(delta_lat / 2) ** 2
        + math.cos(lat1)
        * math.cos(lat2)
        * math.sin(delta_lon / 2) ** 2
    )

    a = min(1.0, max(0.0, a))

    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))

    return RADIO_TIERRA_KM * c


def construir_matriz_distancias(
    nodos: Sequence[Any],
) -> list[list[float]]:
    """
    Construye una matriz simétrica de distancias entre los nodos.

    Cada nodo debe tener:
    - latitud
    - longitud

    La posición [i][j] representa la distancia entre el nodo i
    y el nodo j en kilómetros.
    """
    cantidad = len(nodos)

    matriz = [
        [0.0 for _ in range(cantidad)]
        for _ in range(cantidad)
    ]

    for i in range(cantidad):
        for j in range(i + 1, cantidad):
            distancia = haversine_km(
                nodos[i].latitud,
                nodos[i].longitud,
                nodos[j].latitud,
                nodos[j].longitud,
            )

            matriz[i][j] = distancia
            matriz[j][i] = distancia

    return matriz


def calcular_distancia(
    origen: Any,
    destino: Any,
) -> float:
    """
    Punto central para calcular la distancia entre dos nodos.

    Actualmente utiliza Haversine.
    Posteriormente podrá conectarse con OSRM
    para obtener distancias reales por carretera.
    """
    return haversine_km(
        origen.latitud,
        origen.longitud,
        destino.latitud,
        destino.longitud,
    )


def optimizar_con_ortools(
    nodos: Sequence[Any],
    indice_inicio: int = 0,
    tiempo_maximo_segundos: int = 5,
) -> list[int]:
    """
    Calcula un orden recomendado de visita utilizando OR-Tools.

    Para esta primera versión del piloto:
    - Se utiliza un solo vehículo.
    - El nodo indicado por indice_inicio funciona como inicio y retorno.
    - La matriz de costos se basa en distancia Haversine.
    - Se devuelve una lista con los IDs de los nodos en el orden
      recomendado, sin repetir el nodo inicial al final.
    """
    if not nodos:
        return []

    if indice_inicio < 0 or indice_inicio >= len(nodos):
        raise ValueError("indice_inicio fuera del rango de nodos")

    if tiempo_maximo_segundos <= 0:
        raise ValueError("tiempo_maximo_segundos debe ser mayor que cero")

    if len(nodos) == 1:
        return [nodos[0].id]

    matriz_distancias = construir_matriz_distancias(nodos)

    # OR-Tools utiliza costos enteros. Convertimos kilómetros a metros.
    matriz_costos = [
        [
            int(round(distancia * METROS_POR_KILOMETRO))
            for distancia in fila
        ]
        for fila in matriz_distancias
    ]

    manager = pywrapcp.RoutingIndexManager(
        len(matriz_costos),
        1,
        indice_inicio,
    )

    routing = pywrapcp.RoutingModel(manager)

    def distancia_callback(from_index: int, to_index: int) -> int:
        """Devuelve el costo de viajar entre dos nodos."""
        from_node = manager.IndexToNode(from_index)
        to_node = manager.IndexToNode(to_index)

        return matriz_costos[from_node][to_node]

    transit_callback_index = routing.RegisterTransitCallback(
        distancia_callback
    )

    routing.SetArcCostEvaluatorOfAllVehicles(
        transit_callback_index
    )

    search_parameters = (
        pywrapcp.DefaultRoutingSearchParameters()
    )

    search_parameters.first_solution_strategy = (
        routing_enums_pb2.FirstSolutionStrategy.PATH_CHEAPEST_ARC
    )

    search_parameters.local_search_metaheuristic = (
        routing_enums_pb2.LocalSearchMetaheuristic.GUIDED_LOCAL_SEARCH
    )

    search_parameters.time_limit.seconds = tiempo_maximo_segundos

    solution = routing.SolveWithParameters(
        search_parameters
    )

    if solution is None:
        raise RuntimeError(
            "OR-Tools no pudo encontrar una ruta válida"
        )

    orden = []

    index = routing.Start(0)

    while not routing.IsEnd(index):
        node_index = manager.IndexToNode(index)
        orden.append(nodos[node_index].id)

        index = solution.Value(
            routing.NextVar(index)
        )

    return orden


def optimizar_con_clarke_wright(
    nodos: Sequence[Any],
    indice_inicio: int = 0,
) -> list[int]:
    """
    Calcula un orden recomendado utilizando la heurística
    de Clarke-Wright.

    La implementación utiliza:
    - Un solo nodo de inicio como depósito.
    - Distancias Haversine.
    - Cálculo de ahorros entre pares de nodos.
    - Unión de rutas cuando los extremos permiten la combinación.

    Retorna los IDs de los nodos en el orden recomendado,
    comenzando por el nodo de inicio y sin repetirlo al final.
    """
    if not nodos:
        return []

    if indice_inicio < 0 or indice_inicio >= len(nodos):
        raise ValueError("indice_inicio fuera del rango de nodos")

    if len(nodos) == 1:
        return [nodos[0].id]

    matriz_distancias = construir_matriz_distancias(nodos)
    depot = indice_inicio

    clientes = [
        indice
        for indice in range(len(nodos))
        if indice != depot
    ]

    # Al inicio cada cliente forma una ruta independiente:
    # deposito -> cliente -> deposito
    rutas: dict[int, list[int]] = {
        indice: [indice]
        for indice in clientes
    }

    # Indica a qué ruta pertenece actualmente cada cliente.
    ruta_por_nodo: dict[int, int] = {
        indice: indice
        for indice in clientes
    }

    # Calculamos los ahorros:
    #
    # ahorro(i, j) =
    # distancia(depot, i)
    # + distancia(depot, j)
    # - distancia(i, j)
    ahorros: list[tuple[float, int, int]] = []

    for posicion_i in range(len(clientes)):
        for posicion_j in range(posicion_i + 1, len(clientes)):
            i = clientes[posicion_i]
            j = clientes[posicion_j]

            ahorro = (
                matriz_distancias[depot][i]
                + matriz_distancias[depot][j]
                - matriz_distancias[i][j]
            )

            ahorros.append((ahorro, i, j))

    # Primero intentamos las uniones que generan mayor ahorro.
    ahorros.sort(
        key=lambda elemento: elemento[0],
        reverse=True,
    )

    for _, i, j in ahorros:
        ruta_i_id = ruta_por_nodo[i]
        ruta_j_id = ruta_por_nodo[j]

        # Ya pertenecen a la misma ruta.
        if ruta_i_id == ruta_j_id:
            continue

        ruta_i = rutas[ruta_i_id]
        ruta_j = rutas[ruta_j_id]

        # Caso 1:
        # i está al final de su ruta y j al inicio de la otra.
        if ruta_i[-1] == i and ruta_j[0] == j:
            ruta_combinada = ruta_i + ruta_j
            ruta_base_id = ruta_i_id
            ruta_eliminada_id = ruta_j_id

        # Caso 2:
        # j está al final de su ruta y i al inicio de la otra.
        elif ruta_j[-1] == j and ruta_i[0] == i:
            ruta_combinada = ruta_j + ruta_i
            ruta_base_id = ruta_j_id
            ruta_eliminada_id = ruta_i_id

        else:
            continue

        rutas[ruta_base_id] = ruta_combinada
        del rutas[ruta_eliminada_id]

        for nodo_indice in ruta_combinada:
            ruta_por_nodo[nodo_indice] = ruta_base_id

    # Sin restricciones de capacidad, todas las rutas deberían
    # terminar formando una única ruta.
    if len(rutas) != 1:
        raise RuntimeError(
            "Clarke-Wright no pudo formar una única ruta"
        )

    ruta_indices = next(iter(rutas.values()))

    return [
        nodos[depot].id,
        *[
            nodos[indice].id
            for indice in ruta_indices
        ],
    ]


def calcular_costo_ruta(
    matriz_distancias: list[list[float]],
    ruta_indices: Sequence[int],
    indice_inicio: int,
) -> float:
    """
    Calcula el costo total de una ruta.

    La ruta sale del nodo de inicio, visita todos los nodos
    y regresa al nodo de inicio.
    """
    if not ruta_indices:
        return 0.0

    costo = 0.0
    actual = indice_inicio

    for siguiente in ruta_indices:
        costo += matriz_distancias[actual][siguiente]
        actual = siguiente

    costo += matriz_distancias[actual][indice_inicio]

    return costo


def optimizar_con_busqueda_tabu(
    nodos: Sequence[Any],
    indice_inicio: int = 0,
    iteraciones_maximas: int = 100,
    tamano_tabu: int = 10,
) -> list[int]:
    """
    Mejora la solución de Clarke-Wright utilizando búsqueda tabú.

    El algoritmo:
    1. Obtiene una solución inicial con Clarke-Wright.
    2. Genera vecinos intercambiando posiciones de dos nodos.
    3. Evalúa el costo de cada vecino.
    4. Mantiene una lista tabú para evitar volver inmediatamente
       a movimientos recientes.
    5. Permite una excepción de aspiración cuando una solución
       tabú mejora la mejor solución encontrada.

    Retorna los IDs de los nodos en el orden recomendado,
    comenzando por el nodo de inicio y sin repetirlo al final.
    """
    if not nodos:
        return []

    if indice_inicio < 0 or indice_inicio >= len(nodos):
        raise ValueError("indice_inicio fuera del rango de nodos")

    if iteraciones_maximas <= 0:
        raise ValueError(
            "iteraciones_maximas debe ser mayor que cero"
        )

    if tamano_tabu <= 0:
        raise ValueError(
            "tamano_tabu debe ser mayor que cero"
        )

    if len(nodos) == 1:
        return [nodos[0].id]

    matriz_distancias = construir_matriz_distancias(nodos)

    # Clarke-Wright entrega la solución inicial en IDs.
    ruta_inicial_ids = optimizar_con_clarke_wright(
        nodos,
        indice_inicio=indice_inicio,
    )

    id_a_indice = {
        nodo.id: indice
        for indice, nodo in enumerate(nodos)
    }

    ruta_actual = [
        id_a_indice[nodo_id]
        for nodo_id in ruta_inicial_ids
    ]

    # El primer elemento es el depósito y no debe modificarse.
    mejor_ruta = ruta_actual.copy()

    mejor_costo = calcular_costo_ruta(
        matriz_distancias,
        mejor_ruta[1:],
        indice_inicio,
    )

    costo_actual = mejor_costo

    lista_tabu: deque[tuple[int, int]] = deque(
        maxlen=tamano_tabu
    )

    for _ in range(iteraciones_maximas):
        mejor_candidato = None
        mejor_candidato_costo = math.inf
        mejor_movimiento = None

        # Solo intercambiamos nodos de recolección.
        for posicion_i in range(1, len(ruta_actual) - 1):
            for posicion_j in range(
                posicion_i + 1,
                len(ruta_actual),
            ):
                candidato = ruta_actual.copy()

                nodo_i = candidato[posicion_i]
                nodo_j = candidato[posicion_j]

                candidato[posicion_i], candidato[posicion_j] = (
                    candidato[posicion_j],
                    candidato[posicion_i],
                )

                movimiento = tuple(
                    sorted((nodo_i, nodo_j))
                )

                candidato_costo = calcular_costo_ruta(
                    matriz_distancias,
                    candidato[1:],
                    indice_inicio,
                )

                es_tabu = movimiento in lista_tabu

                # Criterio de aspiración:
                # permitimos un movimiento tabú si mejora
                # la mejor solución global.
                if es_tabu and candidato_costo >= mejor_costo:
                    continue

                if candidato_costo < mejor_candidato_costo:
                    mejor_candidato = candidato
                    mejor_candidato_costo = candidato_costo
                    mejor_movimiento = movimiento

        if mejor_candidato is None:
            break

        ruta_actual = mejor_candidato
        costo_actual = mejor_candidato_costo

        if mejor_movimiento is not None:
            lista_tabu.append(mejor_movimiento)

        if costo_actual < mejor_costo:
            mejor_ruta = ruta_actual.copy()
            mejor_costo = costo_actual

    return [
        nodos[indice].id
        for indice in mejor_ruta
    ]


def comparar_optimizadores(
    nodos: Sequence[Any],
    indice_inicio: int = 0,
    tiempo_maximo_segundos: int = 5,
    iteraciones_maximas: int = 100,
    tamano_tabu: int = 10,
) -> dict[str, Any]:
    """
    Compara la solución de OR-Tools contra la solución
    de Clarke-Wright mejorada con búsqueda tabú.

    La comparación se realiza mediante la distancia total
    de cada ruta en kilómetros, incluyendo el regreso
    al nodo de inicio.

    Retorna:
    - ruta_ortools
    - distancia_ortools_km
    - ruta_heuristica
    - distancia_heuristica_km
    - diferencia_km
    - mejor_metodo
    """
    if not nodos:
        return {
            "ruta_ortools": [],
            "distancia_ortools_km": 0.0,
            "ruta_heuristica": [],
            "distancia_heuristica_km": 0.0,
            "diferencia_km": 0.0,
            "mejor_metodo": "empate",
        }

    if indice_inicio < 0 or indice_inicio >= len(nodos):
        raise ValueError("indice_inicio fuera del rango de nodos")

    matriz_distancias = construir_matriz_distancias(nodos)

    ruta_ortools = optimizar_con_ortools(
        nodos,
        indice_inicio=indice_inicio,
        tiempo_maximo_segundos=tiempo_maximo_segundos,
    )

    ruta_heuristica = optimizar_con_busqueda_tabu(
        nodos,
        indice_inicio=indice_inicio,
        iteraciones_maximas=iteraciones_maximas,
        tamano_tabu=tamano_tabu,
    )

    id_a_indice = {
        nodo.id: indice
        for indice, nodo in enumerate(nodos)
    }

    indices_ortools = [
        id_a_indice[nodo_id]
        for nodo_id in ruta_ortools
    ]

    indices_heuristica = [
        id_a_indice[nodo_id]
        for nodo_id in ruta_heuristica
    ]

    distancia_ortools = calcular_costo_ruta(
        matriz_distancias,
        indices_ortools[1:],
        indice_inicio,
    )

    distancia_heuristica = calcular_costo_ruta(
        matriz_distancias,
        indices_heuristica[1:],
        indice_inicio,
    )

    diferencia = abs(
        distancia_ortools - distancia_heuristica
    )

    if distancia_ortools < distancia_heuristica:
        mejor_metodo = "ortools"
    elif distancia_heuristica < distancia_ortools:
        mejor_metodo = "clarke_wright_tabu"
    else:
        mejor_metodo = "empate"

    return {
        "ruta_ortools": ruta_ortools,
        "distancia_ortools_km": distancia_ortools,
        "ruta_heuristica": ruta_heuristica,
        "distancia_heuristica_km": distancia_heuristica,
        "diferencia_km": diferencia,
        "mejor_metodo": mejor_metodo,
    }


# Límite de búsqueda de OR-Tools que crece con el número de puntos: con pocos puntos
# GLS llega al óptimo en milisegundos y seguir buscando solo agrega espera.
LIMITE_BASE_S = 0.5
LIMITE_POR_PUNTO_S = 0.1


def limite_tiempo_escalado(nro_puntos: int, maximo_segundos: float) -> float:
    """min(maximo, 0.5 + 0.1 × n) segundos. Con 7 puntos: 1.2 s; desde 95 puntos: el máximo."""
    return min(float(maximo_segundos), LIMITE_BASE_S + LIMITE_POR_PUNTO_S * max(nro_puntos, 0))


def repartir_en_rutas(
    matriz_km: Sequence[Sequence[float]],
    nro_vehiculos: int,
    max_paradas_por_ruta: int,
    tiempo_maximo_segundos: float = 10,
) -> list[list[int]]:
    """
    Reparte N puntos entre varios vehículos minimizando la distancia total.

    - Cada vehículo visita como máximo `max_paradas_por_ruta` puntos (el
      equilibrio se hace por número de paradas: no hay pesos por punto).
    - No hay depósito conocido: se usa un nodo ficticio con distancia 0, así
      cada ruta empieza y termina donde convenga (camino abierto). La distancia
      no incluye ir desde la base ni hasta el relleno.
    - `matriz_km[i][j]` es la distancia del punto i al j (puede ser asimétrica).

    Devuelve, por vehículo, la lista de índices de puntos en orden de visita
    (listas vacías para los vehículos que no se usan).
    """
    cantidad = len(matriz_km)
    if nro_vehiculos <= 0:
        raise ValueError("nro_vehiculos debe ser mayor que cero")
    if cantidad == 0:
        return [[] for _ in range(nro_vehiculos)]
    if max_paradas_por_ruta * nro_vehiculos < cantidad:
        raise ValueError(
            "max_paradas_por_ruta × nro_vehiculos no alcanza para todos los puntos"
        )
    if tiempo_maximo_segundos <= 0:
        raise ValueError("tiempo_maximo_segundos debe ser mayor que cero")

    # Índice 0: depósito ficticio; 1..N: puntos.
    costos = [[0] * (cantidad + 1) for _ in range(cantidad + 1)]
    for i in range(cantidad):
        for j in range(cantidad):
            costos[i + 1][j + 1] = int(round(matriz_km[i][j] * METROS_POR_KILOMETRO))

    manager = pywrapcp.RoutingIndexManager(cantidad + 1, nro_vehiculos, 0)
    routing = pywrapcp.RoutingModel(manager)

    def distancia_callback(from_index: int, to_index: int) -> int:
        return costos[manager.IndexToNode(from_index)][manager.IndexToNode(to_index)]

    transito = routing.RegisterTransitCallback(distancia_callback)
    routing.SetArcCostEvaluatorOfAllVehicles(transito)

    def parada_callback(from_index: int) -> int:
        return 0 if manager.IndexToNode(from_index) == 0 else 1

    paradas = routing.RegisterUnaryTransitCallback(parada_callback)
    routing.AddDimensionWithVehicleCapacity(
        paradas, 0, [max_paradas_por_ruta] * nro_vehiculos, True, "Paradas"
    )

    parametros = pywrapcp.DefaultRoutingSearchParameters()
    parametros.first_solution_strategy = (
        routing_enums_pb2.FirstSolutionStrategy.PATH_CHEAPEST_ARC
    )
    parametros.local_search_metaheuristic = (
        routing_enums_pb2.LocalSearchMetaheuristic.GUIDED_LOCAL_SEARCH
    )
    parametros.time_limit.FromMilliseconds(int(tiempo_maximo_segundos * 1000))

    solucion = routing.SolveWithParameters(parametros)
    if solucion is None:
        raise RuntimeError("OR-Tools no pudo repartir los puntos entre los camiones")

    rutas = []
    for vehiculo in range(nro_vehiculos):
        orden = []
        index = solucion.Value(routing.NextVar(routing.Start(vehiculo)))
        while not routing.IsEnd(index):
            orden.append(manager.IndexToNode(index) - 1)
            index = solucion.Value(routing.NextVar(index))
        rutas.append(orden)
    return rutas


def distancia_camino_km(matriz_km: Sequence[Sequence[float]], orden: Sequence[int]) -> float:
    """Distancia de recorrer `orden` de punta a punta (sin volver al inicio)."""
    return sum(matriz_km[a][b] for a, b in zip(orden, orden[1:]))


def ordenar_desde_inicio(
    matriz_km: Sequence[Sequence[float]],
    inicio: int,
    tiempo_maximo_segundos: float = 10,
) -> list[int]:
    """
    Orden de visita de UN vehículo que sale obligatoriamente de `inicio` y
    termina donde convenga (camino abierto), minimizando la distancia.

    Mismos parámetros de búsqueda que `repartir_en_rutas`. Se usa para comparar
    contra la ruta base de referencia con el mismo punto de inicio.
    """
    cantidad = len(matriz_km)
    if cantidad == 0:
        return []
    if not 0 <= inicio < cantidad:
        raise ValueError("inicio fuera del rango de puntos")
    if tiempo_maximo_segundos <= 0:
        raise ValueError("tiempo_maximo_segundos debe ser mayor que cero")
    if cantidad == 1:
        return [inicio]

    # Índices 0..N-1: puntos; N: fin ficticio (llegar a él cuesta 0).
    fin = cantidad
    costos = [[0] * (cantidad + 1) for _ in range(cantidad + 1)]
    for i in range(cantidad):
        for j in range(cantidad):
            costos[i][j] = int(round(matriz_km[i][j] * METROS_POR_KILOMETRO))

    manager = pywrapcp.RoutingIndexManager(cantidad + 1, 1, [inicio], [fin])
    routing = pywrapcp.RoutingModel(manager)

    def distancia_callback(from_index: int, to_index: int) -> int:
        return costos[manager.IndexToNode(from_index)][manager.IndexToNode(to_index)]

    transito = routing.RegisterTransitCallback(distancia_callback)
    routing.SetArcCostEvaluatorOfAllVehicles(transito)

    parametros = pywrapcp.DefaultRoutingSearchParameters()
    parametros.first_solution_strategy = (
        routing_enums_pb2.FirstSolutionStrategy.PATH_CHEAPEST_ARC
    )
    parametros.local_search_metaheuristic = (
        routing_enums_pb2.LocalSearchMetaheuristic.GUIDED_LOCAL_SEARCH
    )
    parametros.time_limit.FromMilliseconds(int(tiempo_maximo_segundos * 1000))

    solucion = routing.SolveWithParameters(parametros)
    if solucion is None:
        raise RuntimeError("OR-Tools no pudo ordenar los puntos desde el inicio fijo")

    orden = []
    index = routing.Start(0)
    while not routing.IsEnd(index):
        orden.append(manager.IndexToNode(index))
        index = solucion.Value(routing.NextVar(index))
    return orden


def vecino_mas_cercano(matriz_km: Sequence[Sequence[float]], inicio: int) -> list[int]:
    """
    Orden determinista "de memoria": desde `inicio`, ir siempre al punto no
    visitado más cercano. Los empates se resuelven por el índice más bajo.
    """
    cantidad = len(matriz_km)
    if cantidad == 0:
        return []
    if not 0 <= inicio < cantidad:
        raise ValueError("inicio fuera del rango de puntos")

    orden = [inicio]
    pendientes = set(range(cantidad)) - {inicio}
    actual = inicio
    while pendientes:
        actual = min(pendientes, key=lambda j: (matriz_km[actual][j], j))
        orden.append(actual)
        pendientes.remove(actual)
    return orden
