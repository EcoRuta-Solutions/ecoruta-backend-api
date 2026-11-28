"""Ruta base de referencia vs optimizada (estimada) y resultados medidos del contenedor real.

Las coordenadas, lecturas y alertas de estas pruebas son de prueba; no son datos reales.
"""

from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import inspect, text

from app import config
from app.models.alerta import TIPO_CONTENEDOR_LLENO, Alerta
from app.models.camion import Camion
from app.models.lectura import Lectura
from app.models.nodo import Nodo
from app.models.punto_critico import PuntoCritico
from app.models.ruta import Ruta
from app.services import comparacion_rutas
from app.services.optimizador_service import ordenar_desde_inicio, vecino_mas_cercano
from conftest import _cargar_script
from test_sensor_prototipo import cabecera, entorno, leer, reporte_campo  # noqa: F401


def matriz_en_linea(posiciones):
    return [[abs(a - b) for b in posiciones] for a in posiciones]


# --- Ruta base de referencia (determinista) -------------------------------------------------


def test_vecino_mas_cercano_orden_esperado():
    # Posiciones sobre una recta: desde 0 va a 1, 2, luego 5 y 6.
    matriz = matriz_en_linea([0, 5, 1, 6, 2])
    assert vecino_mas_cercano(matriz, 0) == [0, 2, 4, 1, 3]


def test_vecino_mas_cercano_empate_por_indice_mas_bajo():
    matriz = matriz_en_linea([0, 1, -1, 3])  # 1 y 2 a la misma distancia del inicio
    assert vecino_mas_cercano(matriz, 0)[:2] == [0, 1]


def test_ruta_base_es_determinista():
    matriz = matriz_en_linea([0, 3.2, -1.7, 8.1, 4.4, -6.0, 2.5])
    primera = comparacion_rutas.ruta_base_referencia(matriz, 0)
    for _ in range(5):
        otra = comparacion_rutas.ruta_base_referencia(matriz, 0)
        assert (otra.orden, otra.distancia_km, otra.duracion_min) == (
            primera.orden, primera.distancia_km, primera.duracion_min
        )


def test_ruta_base_tiempo_con_reglas_del_optimizador(monkeypatch):
    monkeypatch.setattr(config, "OPTIMIZADOR_VELOCIDAD_KMH", 20)
    monkeypatch.setattr(config, "OPTIMIZADOR_MINUTOS_POR_PARADA", 5)
    base = comparacion_rutas.ruta_base_referencia(matriz_en_linea([0, 1, 2, 3]), 0)
    assert base.distancia_km == 3
    assert base.duracion_min == pytest.approx(3 / 20 * 60 + 4 * 5)


# --- Comparación -----------------------------------------------------------------------------


def test_comparacion_mismo_inicio_y_ahorro(monkeypatch):
    monkeypatch.setattr(config, "OPTIMIZADOR_VELOCIDAD_KMH", 20)
    # Desde 0, el vecino más cercano va hacia +1..+4 y vuelve a -1.1: 4 + 5.1 = 9.1 km.
    # Lo óptimo desde 0 es ir primero a -1.1 y luego hasta 4: 1.1 + 5.1 = 6.2 km.
    matriz = matriz_en_linea([0, -1.1, 1, 2, 3, 4])

    comp = comparacion_rutas.comparar(matriz, inicio=0, tiempo_maximo_segundos=1)

    assert comp.ruta_fija.orden[0] == comp.ruta_optimizada.orden[0] == 0
    assert sorted(comp.ruta_fija.orden) == sorted(comp.ruta_optimizada.orden) == list(range(6))
    assert comp.ruta_fija.distancia_km == pytest.approx(9.1)
    assert comp.ruta_optimizada.distancia_km == pytest.approx(6.2)
    assert comp.ahorro_km == pytest.approx(2.9)
    assert comp.ahorro_min == pytest.approx(2.9 / 20 * 60)  # mismas paradas: sale de los km
    assert comp.ahorro_pct == pytest.approx(2.9 / 9.1 * 100)


def test_comparacion_de_un_solo_punto_no_tiene_porcentaje():
    comp = comparacion_rutas.comparar([[0.0]], inicio=0, tiempo_maximo_segundos=1)
    assert (comp.ahorro_km, comp.ahorro_pct) == (0, None)


def test_ordenar_desde_inicio_respeta_el_inicio():
    matriz = matriz_en_linea([5, 0, 10, 2])
    orden = ordenar_desde_inicio(matriz, 2, 1)
    assert orden[0] == 2 and sorted(orden) == [0, 1, 2, 3]


def _puntos_llenos(cliente, Sesion, ids):
    for codigo in ("130101-1", "130101-2", "130101-3", "130101-4"):
        reporte_campo(Sesion, codigo, "lleno", ids["muni"])
    leer(cliente, 92)  # PROTO-UTP lleno por sensor


def test_comparacion_mia_vista_previa_sin_guardar(entorno):
    cliente, Sesion, ids, tokens = entorno
    _puntos_llenos(cliente, Sesion, ids)

    respuesta = cliente.get("/rutas/comparacion-mia", headers=cabecera(tokens, "cond"))

    assert respuesta.status_code == 200, respuesta.text
    cuerpo = respuesta.json()
    assert cuerpo["tipo"] == cuerpo["ahorro"]["tipo"] == "estimado"
    assert "ruta base de referencia" in cuerpo["ruta_fija"]["descripcion"].lower()
    fija, opt = cuerpo["ruta_fija"], cuerpo["ruta_optimizada"]
    # Mismo inicio (punto de id más bajo) y mismos puntos.
    with Sesion() as db:
        id_mas_bajo = db.query(PuntoCritico).order_by(PuntoCritico.id).first().codigo_unico
    assert cuerpo["inicio"]["codigo"] == id_mas_bajo
    assert fija["paradas"][0]["codigo"] == opt["paradas"][0]["codigo"] == id_mas_bajo
    assert sorted(p["codigo"] for p in fija["paradas"]) == sorted(p["codigo"] for p in opt["paradas"])
    assert cuerpo["nro_puntos"] == len(fija["paradas"]) == 5
    parada = fija["paradas"][0]
    assert set(parada) == {"orden", "codigo", "nombre", "lat", "lon"}
    with Sesion() as db:
        assert parada["nombre"] == db.query(PuntoCritico).filter_by(codigo_unico=id_mas_bajo).one().direccion
    # Ahorro coherente y solo km/minutos/%: nada de combustible, CO2 ni paradas evitadas.
    assert set(cuerpo["ahorro"]) == {"tipo", "km", "minutos", "porcentaje"}
    assert cuerpo["ahorro"]["km"] == pytest.approx(fija["distancia_km"] - opt["distancia_km"], abs=1e-3)
    assert cuerpo["ahorro"]["minutos"] == pytest.approx(fija["duracion_min"] - opt["duracion_min"], abs=0.11)
    assert opt["distancia_km"] <= fija["distancia_km"] + 1e-6
    # Vista previa: no crea rutas. Y es determinista para la ruta base.
    with Sesion() as db:
        assert db.query(Ruta).count() == 0
    otra = cliente.get("/rutas/comparacion-mia", headers=cabecera(tokens, "cond")).json()
    assert otra["ruta_fija"] == fija


def test_comparacion_mia_errores_y_roles(entorno):
    cliente, _, _, tokens = entorno
    leer(cliente, 40)  # nada lleno
    assert cliente.get("/rutas/comparacion-mia", headers=cabecera(tokens, "cond")).status_code == 422
    leer(cliente, 95)
    assert cliente.get("/rutas/comparacion-mia", headers=cabecera(tokens, "sin_camion")).status_code == 409
    assert cliente.get("/rutas/comparacion-mia", headers=cabecera(tokens, "muni")).status_code == 403


def test_generar_mia_guarda_la_comparacion(entorno):
    cliente, Sesion, ids, tokens = entorno
    _puntos_llenos(cliente, Sesion, ids)

    respuesta = cliente.post("/rutas/generar-mia", headers=cabecera(tokens, "cond"))

    assert respuesta.status_code == 201, respuesta.text
    cuerpo = respuesta.json()
    # Contrato anterior intacto.
    assert {"nro_puntos", "metodo_distancia", "rutas_reemplazadas", "parametros", "ruta"} <= cuerpo.keys()
    comp = cuerpo["comparacion"]
    assert comp["tipo"] == "estimado"
    with Sesion() as db:
        ruta = db.get(Ruta, cuerpo["ruta"]["ruta_id"])
        assert ruta.distancia_ruta_base_km == comp["ruta_fija"]["distancia_km"]
        assert ruta.duracion_ruta_base_min == comp["ruta_fija"]["duracion_min"]
        assert ruta.ahorro_km == comp["ahorro"]["km"]
        assert ruta.ahorro_min == comp["ahorro"]["minutos"]
        assert ruta.ahorro_pct == comp["ahorro"]["porcentaje"]
        # La ruta guardada sigue siendo la de siempre (sin inicio fijo).
        assert ruta.distancia_km == cuerpo["ruta"]["distancia_km"]


# --- Resultados medidos del contenedor real ------------------------------------------------

T0 = datetime(2026, 11, 20, 15, 10, tzinfo=timezone.utc)  # 10:10 en Lima


def _escenario(Sesion):
    """Lecturas y alertas con horas controladas en el nodo de PROTO-UTP."""
    with Sesion() as db:
        punto = db.query(PuntoCritico).filter_by(codigo_unico="PROTO-UTP").one()
        nodo_id = punto.nodo_id
        lecturas = [
            (0, 40.0), (60, 90.0), (120, 95.0),          # sube y cruza el umbral
            (32 * 60, 10.0),                              # después de recolectar (31 min)
            (115 * 60, 88.0),                             # 12:05 Lima: segundo episodio
            (116 * 60, 50.0),                             # baja sola
        ]
        for segundos, nivel in lecturas:
            db.add(Lectura(nodo_id=nodo_id, fill_pct=nivel, timestamp=T0 + timedelta(seconds=segundos)))
        db.add(Alerta(tipo=TIPO_CONTENEDOR_LLENO, punto_critico_id=punto.id, mensaje="x", nivel_pct=90,
                      activa=False, creada_en=T0 + timedelta(seconds=60),
                      resuelta_en=T0 + timedelta(seconds=60, minutes=30), motivo_resolucion="recolectado"))
        db.add(Alerta(tipo=TIPO_CONTENEDOR_LLENO, punto_critico_id=punto.id, mensaje="y", nivel_pct=88,
                      activa=False, creada_en=T0 + timedelta(minutes=115),
                      resuelta_en=T0 + timedelta(minutes=116), motivo_resolucion="nivel_bajo"))
        db.commit()


def resultados(cliente, tokens, **params):
    return cliente.get("/informes/resultados", params={"codigo": "PROTO-UTP", **params},
                       headers=cabecera(tokens, "muni"))


def test_tiempo_de_respuesta_y_nivel_al_recolectar(entorno):
    cliente, Sesion, _, tokens = entorno
    _escenario(Sesion)

    respuesta = resultados(cliente, tokens)

    assert respuesta.status_code == 200, respuesta.text
    medido = respuesta.json()["medido"]
    assert medido["tipo"] == "medido"
    recolectada, por_nivel = medido["alertas"]
    assert recolectada["tiempo_respuesta_min"] == 30.0
    assert recolectada["nivel_al_recolectar_pct"] == 95.0  # última lectura antes de recolectar
    assert datetime.fromisoformat(recolectada["lectura_al_recolectar_en"]) == T0 + timedelta(seconds=120)
    # Cerrada porque bajó el nivel: no es una recolección.
    assert por_nivel["motivo_resolucion"] == "nivel_bajo"
    assert por_nivel["tiempo_respuesta_min"] is None and por_nivel["nivel_al_recolectar_pct"] is None
    promedios = medido["promedios"]
    assert promedios["tipo"] == "medido"
    assert (promedios["alertas"], promedios["recolectadas"], promedios["resueltas_por_nivel_bajo"]) == (2, 1, 1)
    assert promedios["tiempo_respuesta_min"] == 30.0
    assert promedios["nivel_al_recolectar_pct"] == 95.0


def test_sin_tiempo_de_deteccion_y_nota_del_intervalo(entorno):
    cliente, Sesion, _, tokens = entorno
    _escenario(Sesion)
    cuerpo = resultados(cliente, tokens).json()
    texto = str(cuerpo)
    assert "tiempo_deteccion" not in texto and "primera_lectura_llena" not in texto
    assert any("intervalo_promedio_s" in nota for nota in cuerpo["medido"]["notas"])


def test_funcionamiento_del_sensor(entorno):
    cliente, Sesion, _, tokens = entorno
    _escenario(Sesion)

    func = resultados(cliente, tokens).json()["medido"]["funcionamiento"]

    assert func["lecturas_total"] == 6
    assert datetime.fromisoformat(func["primera_lectura"]) == T0
    assert datetime.fromisoformat(func["ultima_lectura"]) == T0 + timedelta(minutes=116)
    assert func["intervalo_promedio_s"] == round(116 * 60 / 5, 1)
    horas = [(datetime.fromisoformat(h["hora"]).hour, h["lecturas"]) for h in func["lecturas_por_hora"]]
    assert horas == [(10, 4), (11, 0), (12, 2)]  # hora de Lima, con la hora sin datos


def test_rango_de_fechas(entorno):
    cliente, Sesion, _, tokens = entorno
    _escenario(Sesion)
    fuera = resultados(cliente, tokens, desde="2026-11-21", hasta="2026-11-22").json()["medido"]
    assert fuera["alertas"] == [] and fuera["funcionamiento"]["lecturas_total"] == 0
    dentro = resultados(cliente, tokens, desde="2026-11-20", hasta="2026-11-20").json()["medido"]
    assert len(dentro["alertas"]) == 2
    assert resultados(cliente, tokens, desde="2026-11-22", hasta="2026-11-20").status_code == 422


def test_ahorro_acumulado_estimado_excluye_demo(entorno):
    cliente, Sesion, ids, tokens = entorno
    with Sesion() as db:
        demo = Camion(placa="DEM-001", turno="manana", estado="operativo", es_demo=True)
        db.add(demo)
        db.flush()
        dia = date(2026, 11, 20)
        comunes = dict(fecha_inicio=dia, fecha_fin=dia, hora_inicio=datetime(2026, 11, 20, 6),
                       hora_fin=datetime(2026, 11, 20, 8), estado="Pendiente")
        db.add(Ruta(camion_id=ids["CAM-M01"], distancia_ruta_base_km=10, ahorro_km=2, ahorro_min=6, **comunes))
        db.add(Ruta(camion_id=ids["CAM-M02"], distancia_ruta_base_km=5, ahorro_km=-0.5, ahorro_min=-1.5, **comunes))
        db.add(Ruta(camion_id=ids["CAM-M01"], distancia_ruta_base_km=99, ahorro_km=50, ahorro_min=1,
                    es_demo=True, **comunes))
        db.add(Ruta(camion_id=demo.id, distancia_ruta_base_km=99, ahorro_km=50, ahorro_min=1, **comunes))
        db.add(Ruta(camion_id=ids["CAM-M01"], **comunes))  # sin comparación guardada
        db.commit()

    ahorro = resultados(cliente, tokens).json()["ahorro_rutas"]

    assert ahorro["tipo"] == "estimado"
    assert ahorro["rutas"] == 2
    assert (ahorro["distancia_base_km"], ahorro["distancia_optimizada_km"]) == (15.0, 13.5)
    assert (ahorro["ahorro_km"], ahorro["ahorro_min"], ahorro["ahorro_pct"]) == (1.5, 4.5, 10.0)


def test_resultados_404_sin_sensor_y_demo_y_roles(entorno):
    cliente, Sesion, _, tokens = entorno
    assert resultados(cliente, tokens, codigo="130101-1").status_code == 404  # sin sensor
    assert resultados(cliente, tokens, codigo="NO-EXISTE").status_code == 404
    assert cliente.get("/informes/resultados", params={"codigo": "PROTO-UTP"},
                       headers=cabecera(tokens, "cond")).status_code == 403
    with Sesion() as db:
        nodo = db.get(Nodo, db.query(PuntoCritico).filter_by(codigo_unico="PROTO-UTP").one().nodo_id)
        nodo.es_demo = True
        db.commit()
    assert resultados(cliente, tokens).status_code == 404


# --- Migración -----------------------------------------------------------------------------


def test_migracion_comparacion_es_idempotente(db_limpia):
    migracion = _cargar_script("migrar_comparacion_rutas")
    with db_limpia.begin() as c:
        c.execute(text("ALTER TABLE rutas " + ", ".join(f"DROP COLUMN {col}" for col in migracion.COLUMNAS)))
        c.execute(text("ALTER TABLE paradas DROP COLUMN recolectado_en"))

    migracion.migrar(db_limpia)
    migracion.migrar(db_limpia)

    columnas = {c["name"]: c for c in inspect(db_limpia).get_columns("rutas")}
    for col in migracion.COLUMNAS:
        assert columnas[col]["nullable"] is True
    paradas = {c["name"]: c for c in inspect(db_limpia).get_columns("paradas")}
    assert paradas["recolectado_en"]["nullable"] is True
    assert paradas["recolectado_en"]["type"].timezone is True


# --- Límite de tiempo de OR-Tools escalado con el número de puntos ---------------------------


@pytest.mark.parametrize("puntos, maximo, esperado", [
    (0, 10, 0.5), (1, 10, 0.6), (7, 10, 1.2), (50, 10, 5.5), (95, 10, 10.0), (151, 10, 10.0), (7, 1, 1.0),
])
def test_limite_tiempo_escalado(puntos, maximo, esperado):
    from app.services.optimizador_service import limite_tiempo_escalado

    assert limite_tiempo_escalado(puntos, maximo) == pytest.approx(esperado)


def test_ordenar_desde_inicio_respeta_un_limite_fraccionario():
    import time as reloj

    matriz = matriz_en_linea([0, 4.2, -1.3, 7.7, 2.1, -5.5, 3.3])
    antes = reloj.perf_counter()
    orden = ordenar_desde_inicio(matriz, 0, 0.3)
    assert reloj.perf_counter() - antes < 1.5  # no se redondea hacia arriba a segundos enteros
    assert orden[0] == 0 and sorted(orden) == list(range(7))


def test_generar_mia_y_comparacion_usan_el_limite_escalado(entorno, monkeypatch):
    from app.services import generador_rutas, optimizador_service

    cliente, Sesion, ids, tokens = entorno
    _puntos_llenos(cliente, Sesion, ids)  # 5 puntos -> 0.5 + 0.1 × 5 = 1.0 s
    monkeypatch.setattr(config, "OPTIMIZADOR_TIEMPO_MAX_S", 10)
    usados = []

    def espiar(nombre, original):
        def envoltura(*args):
            usados.append((nombre, args[-1]))
            return original(*args)
        return envoltura

    monkeypatch.setattr(generador_rutas, "repartir_en_rutas",
                        espiar("repartir", optimizador_service.repartir_en_rutas))
    monkeypatch.setattr(comparacion_rutas, "ordenar_desde_inicio",
                        espiar("inicio_fijo", optimizador_service.ordenar_desde_inicio))

    assert cliente.get("/rutas/comparacion-mia", headers=cabecera(tokens, "cond")).status_code == 200
    assert usados == [("inicio_fijo", pytest.approx(1.0))]
    usados.clear()
    assert cliente.post("/rutas/generar-mia", headers=cabecera(tokens, "cond")).status_code == 201
    assert usados == [("repartir", pytest.approx(1.0)), ("inicio_fijo", pytest.approx(1.0))]


def test_generar_por_turno_sigue_con_el_maximo(monkeypatch):
    """POST /rutas/generar (rutas grandes por turno) no cambia: usa OPTIMIZADOR_TIEMPO_MAX_S."""
    import inspect as inspeccion

    from app.services import generador_rutas

    fuente = inspeccion.getsource(generador_rutas.generar_rutas_turno)
    assert "config.OPTIMIZADOR_TIEMPO_MAX_S" in fuente and "limite_tiempo_escalado" not in fuente


# --- Espera evitada frente a la ruta fija (horario de zonas_ruta) ---------------------------

from datetime import time as hora_del_dia  # noqa: E402
from zoneinfo import ZoneInfo  # noqa: E402

from app.models.ruta import Parada  # noqa: E402
from app.models.zona_ruta import ZonaRuta  # noqa: E402
from app.services.resultados_service import proxima_pasada_fija  # noqa: E402

LIMA = ZoneInfo("America/Lima")


def lima(dia, h, m=0, s=0):
    return datetime(2026, 11, dia, h, m, s, tzinfo=LIMA)


@pytest.mark.parametrize("creada, inicio, esperada", [
    (lima(20, 4, 0), hora_del_dia(5, 30), lima(20, 5, 30)),      # antes: el mismo día
    (lima(20, 6, 0), hora_del_dia(5, 30), lima(21, 5, 30)),      # después: al día siguiente
    (lima(20, 5, 30), hora_del_dia(5, 30), lima(21, 5, 30)),     # justo a la hora: la siguiente
    (lima(20, 23, 0), hora_del_dia(21, 30), lima(21, 21, 30)),   # noche, ya pasó
    (lima(21, 0, 30), hora_del_dia(21, 30), lima(21, 21, 30)),   # noche, pasada la medianoche
])
def test_proxima_pasada_fija(creada, inicio, esperada):
    assert proxima_pasada_fija(creada.astimezone(timezone.utc), inicio) == esperada


def _horarios_zonas(Sesion):
    with Sesion() as db:
        for codigo, turno, tramo, inicio, fin in [
            ("M-1", "manana", 1, hora_del_dia(5, 30), hora_del_dia(7, 30)),
            ("M-1", "manana", 2, hora_del_dia(5, 0), hora_del_dia(9, 30)),   # tramo 2: no cuenta
            ("M-2", "manana", 1, hora_del_dia(6, 0), hora_del_dia(8, 0)),    # más tarde: no cuenta
            ("N-1", "noche", 1, hora_del_dia(21, 30), hora_del_dia(0, 0)),
        ]:
            db.add(ZonaRuta(codigo=codigo, turno=turno, tramo=tramo, recojo_inicio=inicio, recojo_fin=fin))
        db.commit()


def _recoleccion(Sesion, ids, creada, resuelta, turno="manana", recolectado_en="igual", camion="CAM-M01",
                 motivo="recolectado"):
    """Alerta de PROTO-UTP y (si motivo=recolectado) la parada de la ruta que la recolectó."""
    with Sesion() as db:
        punto = db.query(PuntoCritico).filter_by(codigo_unico="PROTO-UTP").one()
        db.add(Alerta(tipo=TIPO_CONTENEDOR_LLENO, punto_critico_id=punto.id, mensaje="x", nivel_pct=90,
                      activa=False, creada_en=creada, resuelta_en=resuelta, motivo_resolucion=motivo))
        if motivo == "recolectado":
            dia = resuelta.astimezone(LIMA).date()
            ruta = Ruta(fecha_inicio=dia, fecha_fin=dia, hora_inicio=datetime.combine(dia, hora_del_dia(5)),
                        hora_fin=datetime.combine(dia, hora_del_dia(9)), camion_id=ids[camion],
                        estado="en_proceso", turno=turno)
            db.add(ruta)
            db.flush()
            db.add(Parada(ruta_id=ruta.id, punto_critico_id=punto.id, orden=1, recolectado=True,
                          recolectado_en=resuelta if recolectado_en == "igual" else recolectado_en))
        db.commit()


def alertas_de(cliente, tokens):
    medido = resultados(cliente, tokens).json()["medido"]
    return medido["alertas"], medido["promedios"]


def test_espera_evitada_turno_manana(entorno):
    cliente, Sesion, ids, tokens = entorno
    _horarios_zonas(Sesion)
    _recoleccion(Sesion, ids, creada=lima(20, 4, 0), resuelta=lima(20, 4, 30))

    [alerta], promedios = alertas_de(cliente, tokens)

    assert alerta["enlace_parada"] == "recolectado_en"
    assert alerta["turno_ruta_fija"] == "manana"
    # Inicio más temprano del TRAMO 1 de la mañana: 05:30 (no el 05:00 del tramo 2 ni el 06:00 de M-2).
    assert datetime.fromisoformat(alerta["proxima_pasada_fija_en"]) == lima(20, 5, 30)
    esperas = (alerta["espera_ruta_fija_min"], alerta["espera_real_min"], alerta["espera_evitada_min"])
    assert esperas == (90.0, 30.0, 60.0)
    assert alerta["espera_real_min"] == alerta["tiempo_respuesta_min"]
    assert promedios["alertas_con_espera_evitada"] == 1
    promedio = (promedios["espera_ruta_fija_min"], promedios["espera_real_min"], promedios["espera_evitada_min"])
    assert promedio == (90.0, 30.0, 60.0)


def test_espera_evitada_turno_noche_y_negativa_y_promedios(entorno):
    cliente, Sesion, ids, tokens = entorno
    _horarios_zonas(Sesion)
    # Noche, creada a las 23:00 -> pasada fija al día siguiente 21:30 (1350 min); real 40 min.
    _recoleccion(Sesion, ids, creada=lima(20, 23, 0), resuelta=lima(20, 23, 40), turno="noche")
    # Mañana, creada a las 05:29 -> pasada fija a las 05:30 (1 min); real 30 min: negativa tal cual.
    _recoleccion(Sesion, ids, creada=lima(22, 5, 29), resuelta=lima(22, 5, 59), camion="CAM-M02")
    # Cerrada por nivel bajo: sin esperas.
    _recoleccion(Sesion, ids, creada=lima(23, 10), resuelta=lima(23, 10, 5), motivo="nivel_bajo")

    (noche, negativa, nivel_bajo), promedios = alertas_de(cliente, tokens)

    assert datetime.fromisoformat(noche["proxima_pasada_fija_en"]) == lima(21, 21, 30)
    assert (noche["espera_ruta_fija_min"], noche["espera_evitada_min"]) == (1350.0, 1310.0)
    assert (negativa["espera_ruta_fija_min"], negativa["espera_evitada_min"]) == (1.0, -29.0)
    for clave in ("enlace_parada", "proxima_pasada_fija_en", "espera_ruta_fija_min",
                  "espera_real_min", "espera_evitada_min"):
        assert nivel_bajo[clave] is None
    assert promedios["alertas_con_espera_evitada"] == 2
    assert promedios["espera_ruta_fija_min"] == pytest.approx((1350 + 1) / 2)
    assert promedios["espera_real_min"] == pytest.approx((40 + 30) / 2)
    assert promedios["espera_evitada_min"] == pytest.approx((1310 - 29) / 2)


def test_turno_tarde_sin_horario_da_null(entorno):
    cliente, Sesion, ids, tokens = entorno
    _horarios_zonas(Sesion)  # no hay rutas de la tarde en zonas_ruta
    _recoleccion(Sesion, ids, creada=lima(20, 14, 0), resuelta=lima(20, 14, 20), turno="tarde")

    [alerta], promedios = alertas_de(cliente, tokens)

    assert alerta["turno_ruta_fija"] == "tarde" and alerta["enlace_parada"] == "recolectado_en"
    assert alerta["proxima_pasada_fija_en"] is None and alerta["espera_evitada_min"] is None
    assert alerta["tiempo_respuesta_min"] == 20.0  # la medida sigue estando
    assert promedios["alertas_con_espera_evitada"] == 0 and promedios["espera_evitada_min"] is None


def test_respaldo_por_fecha_y_ambiguedad(entorno):
    cliente, Sesion, ids, tokens = entorno
    _horarios_zonas(Sesion)
    # Recolección antigua sin recolectado_en: única parada del día -> enlace por fecha.
    _recoleccion(Sesion, ids, creada=lima(20, 4, 0), resuelta=lima(20, 4, 30), recolectado_en=None)
    [alerta], _ = alertas_de(cliente, tokens)
    assert alerta["enlace_parada"] == "fecha_ruta" and alerta["espera_evitada_min"] == 60.0

    # Una segunda parada sin hora el mismo día: ambigua -> no se adivina.
    with Sesion() as db:
        punto = db.query(PuntoCritico).filter_by(codigo_unico="PROTO-UTP").one()
        dia = date(2026, 11, 20)
        ruta = Ruta(fecha_inicio=dia, fecha_fin=dia, hora_inicio=datetime(2026, 11, 20, 5),
                    hora_fin=datetime(2026, 11, 20, 9), camion_id=ids["CAM-M02"], estado="Completado",
                    turno="manana")
        db.add(ruta)
        db.flush()
        db.add(Parada(ruta_id=ruta.id, punto_critico_id=punto.id, orden=1, recolectado=True))
        db.commit()
    [alerta], _ = alertas_de(cliente, tokens)
    assert alerta["enlace_parada"] is None and alerta["espera_evitada_min"] is None
    assert alerta["tiempo_respuesta_min"] == 30.0


def test_sin_parada_enlazable_da_null(entorno):
    cliente, Sesion, ids, tokens = entorno
    _horarios_zonas(Sesion)
    # La parada guardó una hora que no coincide con resuelta_en (fuera del margen) y no hay respaldo.
    _recoleccion(Sesion, ids, creada=lima(20, 4, 0), resuelta=lima(20, 4, 30),
                 recolectado_en=lima(20, 4, 30, 10))
    [alerta], _ = alertas_de(cliente, tokens)
    assert alerta["enlace_parada"] is None and alerta["espera_evitada_min"] is None


def test_enlace_por_recolectado_en_con_patch_real(entorno):
    """PATCH guarda recolectado_en con la misma hora que resuelta_en, y gana sobre el respaldo por fecha."""
    cliente, Sesion, ids, tokens = entorno
    _horarios_zonas(Sesion)
    leer(cliente, 95)  # alerta real
    ruta = cliente.post("/rutas/generar-mia", headers=cabecera(tokens, "cond")).json()["ruta"]
    with Sesion() as db:  # otra parada de PROTO-UTP recolectada hoy, sin hora (haría ambiguo el respaldo)
        punto = db.query(PuntoCritico).filter_by(codigo_unico="PROTO-UTP").one()
        otra = Ruta(fecha_inicio=date.today(), fecha_fin=date.today(), hora_inicio=datetime.now(),
                    hora_fin=datetime.now(), camion_id=ids["CAM-M02"], estado="Completado", turno="noche")
        db.add(otra)
        db.flush()
        db.add(Parada(ruta_id=otra.id, punto_critico_id=punto.id, orden=1, recolectado=True))
        db.commit()
    detalle = cliente.get(f"/rutas/{ruta['ruta_id']}", headers=cabecera(tokens, "cond")).json()
    parada = next(p for p in detalle["paradas"] if p["punto_critico"]["codigo"] == "PROTO-UTP")
    assert parada["recolectado_en"] is None

    marcada = cliente.patch(f"/rutas/{ruta['ruta_id']}/paradas/{parada['id']}", json={"recolectado": True},
                            headers=cabecera(tokens, "cond"))

    assert marcada.status_code == 200
    with Sesion() as db:
        alerta = db.query(Alerta).one()
        guardada = db.get(Parada, parada["id"])
        assert guardada.recolectado_en is not None
        assert guardada.recolectado_en == alerta.resuelta_en
    [fila], _ = alertas_de(cliente, tokens)
    assert fila["enlace_parada"] == "recolectado_en"
    assert fila["turno_ruta_fija"] == "manana"  # la ruta del conductor, no la otra (noche)
    assert fila["espera_evitada_min"] is not None

    # Volver a marcarla no cambia la hora; desmarcarla la pone en null.
    otra_vez = cliente.patch(f"/rutas/{ruta['ruta_id']}/paradas/{parada['id']}", json={"recolectado": True},
                             headers=cabecera(tokens, "cond")).json()
    assert datetime.fromisoformat(otra_vez["recolectado_en"]) == guardada.recolectado_en
    desmarcada = cliente.patch(f"/rutas/{ruta['ruta_id']}/paradas/{parada['id']}", json={"recolectado": False},
                               headers=cabecera(tokens, "cond"))
    assert desmarcada.status_code == 200 and desmarcada.json()["recolectado_en"] is None


def test_notas_de_espera(entorno):
    cliente, _, _, tokens = entorno
    notas = " ".join(resultados(cliente, tokens).json()["medido"]["notas"])
    assert "espera_real_min: MEDIDA" in notas and "fecha_ruta" in notas
    assert "proxima_pasada_fija_en: según el horario de inicio del turno (zonas_ruta)" in notas
    assert "SUPUESTO" not in notas


# --- Bloque "espera" en GET /rutas/comparacion-mia ---------------------------------------

CLAVES_COMPARACION = {"tipo", "metodo_distancia", "nro_puntos", "inicio", "ruta_fija", "ruta_optimizada",
                      "ahorro", "parametros", "notas", "espera"}


def comparacion(cliente, tokens):
    respuesta = cliente.get("/rutas/comparacion-mia", headers=cabecera(tokens, "cond"))
    assert respuesta.status_code == 200, respuesta.text
    return respuesta.json()


def test_espera_con_alerta_de_sensor_activa(entorno):
    cliente, Sesion, ids, tokens = entorno
    _horarios_zonas(Sesion)  # mañana: 05:30
    leer(cliente, 92)  # PROTO-UTP lleno: alerta activa
    with Sesion() as db:  # la alerta se creó hace 90 minutos
        alerta = db.query(Alerta).one()
        alerta.creada_en = datetime.now(timezone.utc) - timedelta(minutes=90)
        db.commit()
        creada = db.query(Alerta).one().creada_en

    cuerpo = comparacion(cliente, tokens)

    assert set(cuerpo) == CLAVES_COMPARACION  # el resto del contrato no cambia
    espera = cuerpo["espera"]
    assert espera["tipo"] == "supuesto"
    assert (espera["turno"], espera["hora_inicio_ruta_fija"]) == ("manana", "05:30")
    assert any(nota.startswith("proxima_pasada_fija_en: según el horario de inicio del turno (zonas_ruta)")
               for nota in espera["notas"])
    assert not any("SUPUESTO" in nota for nota in espera["notas"])
    [punto] = espera["puntos"]
    assert punto["codigo"] == "PROTO-UTP"
    assert datetime.fromisoformat(punto["alerta_creada_en"]) == creada
    esperada = proxima_pasada_fija(creada, hora_del_dia(5, 30))  # misma regla que /informes/resultados
    assert datetime.fromisoformat(punto["proxima_pasada_fija_en"]) == esperada
    assert punto["espera_ruta_fija_min"] == round((esperada - creada).total_seconds() / 60, 2)
    assert punto["espera_hasta_ahora_min"] == pytest.approx(90, abs=1)


def test_espera_null_sin_alerta_de_sensor_activa(entorno):
    cliente, Sesion, ids, tokens = entorno
    _horarios_zonas(Sesion)
    reporte_campo(Sesion, "130101-1", "lleno", ids["muni"])  # punto sin sensor: no cuenta
    assert comparacion(cliente, tokens)["espera"] is None

    leer(cliente, 95)
    leer(cliente, 40)  # bajó: alerta resuelta y PROTO-UTP fuera de la ruta
    cuerpo = comparacion(cliente, tokens)
    assert cuerpo["espera"] is None and set(cuerpo) == CLAVES_COMPARACION


def test_espera_turno_sin_horario_da_null_en_la_pasada(entorno):
    cliente, Sesion, ids, tokens = entorno
    _horarios_zonas(Sesion)  # no hay horario de la tarde
    with Sesion() as db:
        db.get(Camion, ids["CAM-M01"]).turno = "tarde"
        db.commit()
    leer(cliente, 92)

    espera = comparacion(cliente, tokens)["espera"]

    assert (espera["turno"], espera["hora_inicio_ruta_fija"]) == ("tarde", None)
    [punto] = espera["puntos"]
    assert punto["proxima_pasada_fija_en"] is None and punto["espera_ruta_fija_min"] is None
    assert punto["espera_hasta_ahora_min"] >= 0


def test_espera_excluye_sensores_demo(entorno):
    cliente, Sesion, ids, tokens = entorno
    _horarios_zonas(Sesion)
    leer(cliente, 92)
    with Sesion() as db:
        nodo = db.get(Nodo, db.query(PuntoCritico).filter_by(codigo_unico="PROTO-UTP").one().nodo_id)
        nodo.es_demo = True
        db.commit()
    assert comparacion(cliente, tokens)["espera"] is None


def test_generar_mia_no_cambia_con_el_bloque_espera(entorno):
    cliente, Sesion, ids, tokens = entorno
    _horarios_zonas(Sesion)
    leer(cliente, 92)
    cuerpo = cliente.post("/rutas/generar-mia", headers=cabecera(tokens, "cond")).json()
    assert cuerpo["comparacion"]["espera"] is None  # el bloque es solo de la vista previa
    assert {"nro_puntos", "metodo_distancia", "rutas_reemplazadas", "parametros", "ruta"} <= cuerpo.keys()
