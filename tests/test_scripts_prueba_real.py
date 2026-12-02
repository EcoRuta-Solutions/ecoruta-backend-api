"""scripts/ubicar_prototipo.py y scripts/limpiar_datos_prueba.py (preparación de la prueba real).

Coordenadas, lecturas, alertas y rutas de prueba; no son datos reales.
"""

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import func, text
from sqlalchemy.orm import sessionmaker

from app.models.alerta import TIPO_CONTENEDOR_LLENO, Alerta
from app.models.camion import Camion
from app.models.lectura import Lectura
from app.models.nodo import Nodo
from app.models.punto_critico import PuntoCritico
from app.models.reporte_campo import ReporteCampo
from app.models.ruta import Parada, Ruta
from app.models.usuario import Usuario
from app.models.zona_ruta import ZonaRuta
from conftest import _cargar_script, importador, prototipo

ubicador = _cargar_script("ubicar_prototipo")
limpieza = _cargar_script("limpiar_datos_prueba")

LIMA = ZoneInfo("America/Lima")
LAT0, LON0 = -8.1105, -79.0275
LAT1, LON1 = -8.1120, -79.0301


@pytest.fixture
def base(db_limpia, csv_prueba):
    importador.importar(db_limpia, csv_prueba)  # 4 puntos oficiales
    prototipo.crear(db_limpia, LAT0, LON0)
    return db_limpia


def ubicacion_en_bd(engine):
    with engine.connect() as c:
        return c.execute(text(
            "SELECT ST_Y(p.ubicacion), ST_X(p.ubicacion), p.este_utm17s, p.norte_utm17s, n.latitud, n.longitud, "
            "p.referencia, p.direccion FROM puntos_criticos p JOIN nodos n ON n.id = p.nodo_id "
            "WHERE p.codigo_unico = 'PROTO-UTP'"
        )).one()


# --- ubicar_prototipo ------------------------------------------------------------------------


def test_ubicar_actualiza_punto_geometria_utm_y_sensor(base):
    anterior, nueva = ubicador.ubicar(base, LAT1, LON1, referencia="Puerta 2")

    assert (anterior.lat, anterior.lon) == pytest.approx((LAT0, LON0))
    lat, lon, este, norte, nlat, nlon, referencia, direccion = ubicacion_en_bd(base)
    assert direccion == "Prototipo EcoRuta (UTP)"  # sin --direccion no cambia
    assert (lat, lon) == pytest.approx((LAT1, LON1))
    assert (nlat, nlon) == pytest.approx((LAT1, LON1))  # el sensor también
    assert referencia == "Puerta 2"
    with base.connect() as c:
        utm = c.execute(text(
            "SELECT round(ST_X(ST_Transform(ST_SetSRID(ST_MakePoint(:lon, :lat), 4326), 32717))), "
            "round(ST_Y(ST_Transform(ST_SetSRID(ST_MakePoint(:lon, :lat), 4326), 32717)))"
        ), {"lat": LAT1, "lon": LON1}).one()
    assert (este, norte) == tuple(int(v) for v in utm)
    assert 700_000 < este < 730_000 and 9_090_000 < norte < 9_110_000  # Trujillo en UTM 17S
    assert (nueva.lat, nueva.este_utm17s) == (pytest.approx(LAT1), este)


def test_utm_coincide_con_el_listado_oficial(base):
    # Con las coordenadas del punto oficial 130101-1, la UTM debe ser la del listado.
    ubicador.ubicar(base, -8.084408, -79.045583)
    assert ubicacion_en_bd(base)[2:4] == (715371, 9105854)


def test_ubicar_es_idempotente_y_conserva_referencia(base):
    ubicador.ubicar(base, LAT1, LON1, referencia="Puerta 2")
    primera = ubicacion_en_bd(base)
    _, nueva = ubicador.ubicar(base, LAT1, LON1)  # sin --referencia: no la borra
    assert ubicacion_en_bd(base) == primera
    assert nueva.referencia == "Puerta 2"


@pytest.mark.parametrize("lat, lon", [(-8.20, -79.03), (-8.11, -78.90), (8.11, -79.03), (-79.03, -8.11), (91, 0)])
def test_ubicar_fuera_de_trujillo_no_cambia_nada(base, lat, lon):
    antes = ubicacion_en_bd(base)
    with pytest.raises(ubicador.CoordenadaInvalida):
        ubicador.ubicar(base, lat, lon)
    assert ubicacion_en_bd(base) == antes
    assert ubicador.main(["--lat", str(lat), "--lon", str(lon), "--si"], engine=base) == 1


def test_ubicar_sin_prototipo_da_error(db_limpia):
    with pytest.raises(ubicador.PrototipoNoExiste):
        ubicador.ubicar(db_limpia, LAT1, LON1)
    assert ubicador.main(["--lat", str(LAT1), "--lon", str(LON1), "--si"], engine=db_limpia) == 1


def test_ubicar_main_pide_confirmacion(base, capsys):
    antes = ubicacion_en_bd(base)
    assert ubicador.main(["--lat", str(LAT1), "--lon", str(LON1)], engine=base, preguntar=lambda _: "no") == 0
    assert ubicacion_en_bd(base) == antes
    salida = capsys.readouterr().out
    assert "ahora:" in salida and "nueva:" in salida and "Cancelado" in salida

    assert ubicador.main(["--lat", str(LAT1), "--lon", str(LON1)], engine=base, preguntar=lambda _: "si") == 0
    assert ubicacion_en_bd(base)[:2] == pytest.approx((LAT1, LON1))


def test_ubicar_main_con_si_no_pregunta(base):
    def no_preguntar(_):
        raise AssertionError("no debía preguntar")

    assert ubicador.main(["--lat", str(LAT1), "--lon", str(LON1), "--si"], engine=base, preguntar=no_preguntar) == 0
    assert ubicacion_en_bd(base)[:2] == pytest.approx((LAT1, LON1))


def test_estado_matriz():
    sin_proto = {"codigos": ["130101-1"], "coordenadas": {"130101-1": [-8.08, -79.04]}, "distancias_m": [[0]]}
    assert "no incluye PROTO-UTP" in ubicador.estado_matriz(LAT1, LON1, sin_proto)
    assert "osrm_parcial" in ubicador.estado_matriz(LAT1, LON1, sin_proto)

    con_proto = {"codigos": ["PROTO-UTP"], "coordenadas": {"PROTO-UTP": [round(LAT1, 6), round(LON1, 6)]},
                 "distancias_m": [[0]]}
    assert "al día" in ubicador.estado_matriz(LAT1, LON1, con_proto)
    desactualizada = ubicador.estado_matriz(LAT0, LON0, con_proto)
    assert "ubicación anterior" in desactualizada and "calcular_matriz_distancias.py" in desactualizada


DIRECCION = "Calle Los Rubies 605, Trujillo"


def test_ubicar_con_direccion_la_actualiza(base):
    anterior, nueva = ubicador.ubicar(base, LAT1, LON1, direccion=f"  {DIRECCION}  ")

    assert anterior.direccion == "Prototipo EcoRuta (UTP)"
    assert nueva.direccion == DIRECCION
    assert ubicacion_en_bd(base)[7] == DIRECCION
    # Volver a correrlo sin --direccion la conserva.
    _, otra = ubicador.ubicar(base, LAT1, LON1)
    assert otra.direccion == DIRECCION


def test_ubicar_direccion_vacia_no_cambia_nada(base):
    antes = ubicacion_en_bd(base)
    with pytest.raises(ubicador.CoordenadaInvalida):
        ubicador.ubicar(base, LAT1, LON1, direccion="   ")
    assert ubicacion_en_bd(base) == antes
    assert ubicador.main(["--lat", str(LAT1), "--lon", str(LON1), "--direccion", " ", "--si"], engine=base) == 1
    assert ubicacion_en_bd(base) == antes


def test_ubicar_main_direccion_vista_previa_y_confirmacion(base, capsys):
    args = ["--lat", str(LAT1), "--lon", str(LON1), "--direccion", DIRECCION]
    antes = ubicacion_en_bd(base)

    assert ubicador.main(args, engine=base, preguntar=lambda _: "no") == 0
    salida = capsys.readouterr().out
    assert "direccion='Prototipo EcoRuta (UTP)'" in salida  # antes
    assert f"direccion={DIRECCION!r}" in salida              # después
    assert ubicacion_en_bd(base) == antes                    # "no": nada cambia

    assert ubicador.main(args, engine=base, preguntar=lambda _: "si") == 0
    assert ubicacion_en_bd(base)[7] == DIRECCION
    assert f"direccion={DIRECCION!r}" in capsys.readouterr().out.split("Actualizado:")[1]


def test_ubicar_main_direccion_con_si_no_pregunta(base):
    def no_preguntar(_):
        raise AssertionError("no debía preguntar")

    args = ["--lat", str(LAT1), "--lon", str(LON1), "--direccion", DIRECCION, "--si"]
    assert ubicador.main(args, engine=base, preguntar=no_preguntar) == 0
    assert ubicacion_en_bd(base)[7] == DIRECCION


# --- limpiar_datos_prueba ----------------------------------------------------------------------

DIA = date(2026, 11, 29)


def lima(h, m=0, dia=DIA):
    return datetime.combine(dia, time(h, m), tzinfo=LIMA)


@pytest.fixture
def datos(base):
    """Datos de prueba dentro (09:00–11:00 del 29) y fuera del rango, de PROTO-UTP y de otro punto."""
    Sesion = sessionmaker(bind=base, autoflush=False)
    with Sesion() as db:
        proto = db.query(PuntoCritico).filter_by(codigo_unico="PROTO-UTP").one()
        oficial = db.query(PuntoCritico).filter_by(codigo_unico="130101-1").one()
        otro_nodo = Nodo(codigo="OTRO-01", nombre="otro", latitud=-8.1, longitud=-79.0)
        camion = Camion(placa="CAM-T01", turno="manana", estado="operativo")
        usuario = Usuario(email="u@prueba.test", nombre="u", password_hash="x", rol="conductor")
        db.add_all([otro_nodo, camion, usuario])
        db.add(ZonaRuta(codigo="M-1", turno="manana", tramo=1, recojo_inicio=time(5, 30), recojo_fin=time(7, 30)))
        db.flush()
        for momento in (lima(9), lima(10, 30), lima(8, 59), lima(11, 1)):  # 2 dentro, 2 fuera
            db.add(Lectura(nodo_id=proto.nodo_id, fill_pct=50, timestamp=momento))
        db.add(Lectura(nodo_id=otro_nodo.id, fill_pct=50, timestamp=lima(10)))  # otro sensor, dentro
        for momento in (lima(9, 30), lima(12)):
            db.add(Alerta(tipo=TIPO_CONTENEDOR_LLENO, punto_critico_id=proto.id, mensaje="x", activa=False,
                          creada_en=momento))
        db.add(Alerta(tipo=TIPO_CONTENEDOR_LLENO, punto_critico_id=oficial.id, mensaje="y", activa=True,
                      creada_en=lima(10)))
        for punto, momento in ((proto, lima(9, 45)), (proto, lima(7)), (oficial, lima(10))):
            db.add(ReporteCampo(punto_critico_id=punto.id, usuario_id=usuario.id, estado="lleno", creado_en=momento))

        def ruta(estado, inicio, puntos):
            r = Ruta(fecha_inicio=inicio.date(), fecha_fin=inicio.date(), hora_inicio=inicio.replace(tzinfo=None),
                     hora_fin=(inicio + timedelta(hours=1)).replace(tzinfo=None), camion_id=camion.id, estado=estado)
            db.add(r)
            db.flush()
            for orden, p in enumerate(puntos, start=1):
                db.add(Parada(ruta_id=r.id, punto_critico_id=p.id, orden=orden))
            return r

        ruta("Pendiente", lima(9, 15), [proto, oficial])    # dentro, no iniciada, con PROTO
        ruta("en_proceso", lima(9, 20), [proto])            # dentro, iniciada
        ruta("Completado", lima(9, 25), [proto])            # dentro, iniciada
        ruta("Pendiente", lima(9, 30), [oficial])           # dentro, sin PROTO
        ruta("Pendiente", lima(13), [proto])                # fuera
        db.commit()
    return base


def conteos(engine):
    tablas = ("lecturas", "alertas", "reportes_campo", "rutas", "paradas",
              "usuarios", "camiones", "conductores", "puntos_criticos", "zonas_ruta", "nodos")
    with engine.connect() as c:
        return {t: c.scalar(text(f"SELECT count(*) FROM {t}")) for t in tablas}


INTOCABLES = ("usuarios", "camiones", "conductores", "puntos_criticos", "zonas_ruta", "nodos")
RANGO = ["--desde", "2026-11-29 09:00", "--hasta", "2026-11-29 11:00"]


def test_vista_previa_no_borra_nada(datos, capsys):
    antes = conteos(datos)
    filtro = limpieza.crear_filtro("2026-11-29 09:00", "2026-11-29 11:00", "PROTO-UTP")

    vista = limpieza.limpiar(datos, filtro)  # ejecutar=False por defecto

    assert vista == {"paradas": 2, "rutas": 1, "alertas": 1, "lecturas": 2, "reportes_campo": 1}
    assert conteos(datos) == antes
    assert limpieza.main([*RANGO, "--codigo", "PROTO-UTP"], engine=datos) == 0
    assert limpieza.main([*RANGO, "--codigo", "PROTO-UTP", "--dry-run"], engine=datos) == 0
    assert conteos(datos) == antes
    assert "Vista previa" in capsys.readouterr().out


def test_ejecutar_borra_solo_lo_del_rango_y_punto(datos):
    antes = conteos(datos)

    assert limpieza.main([*RANGO, "--codigo", "PROTO-UTP", "--ejecutar", "--si"], engine=datos) == 0

    despues = conteos(datos)
    assert despues["lecturas"] == antes["lecturas"] - 2      # la del otro sensor y las de fuera quedan
    assert despues["alertas"] == antes["alertas"] - 1        # la de 12:00 y la del punto oficial quedan
    assert despues["reportes_campo"] == antes["reportes_campo"] - 1
    assert despues["rutas"] == antes["rutas"] - 1            # solo la pendiente con PROTO dentro del rango
    assert despues["paradas"] == antes["paradas"] - 2        # con sus 2 paradas
    for tabla in INTOCABLES:
        assert despues[tabla] == antes[tabla]
    with datos.connect() as c:
        estados = sorted(c.scalars(text("SELECT estado FROM rutas")))
    assert estados == ["Completado", "Pendiente", "Pendiente", "en_proceso"]


def test_es_idempotente(datos):
    filtro = limpieza.crear_filtro("2026-11-29 09:00", "2026-11-29 11:00", "PROTO-UTP")
    limpieza.limpiar(datos, filtro, ejecutar=True)
    despues = conteos(datos)

    segunda = limpieza.limpiar(datos, filtro, ejecutar=True)

    assert segunda == dict.fromkeys(limpieza.TABLAS, 0)
    assert conteos(datos) == despues


def test_incluir_rutas_iniciadas(datos):
    filtro = limpieza.crear_filtro("2026-11-29 09:00", "2026-11-29 11:00", "PROTO-UTP", incluir_rutas_iniciadas=True)
    filas = limpieza.limpiar(datos, filtro, ejecutar=True)
    assert (filas["rutas"], filas["paradas"]) == (3, 4)
    with datos.connect() as c:
        assert c.scalar(text("SELECT count(*) FROM rutas WHERE lower(estado) IN ('en_proceso', 'completado')")) == 0


def test_sin_codigo_aplica_a_todos_los_puntos(datos):
    antes = conteos(datos)
    filas = limpieza.limpiar(datos, limpieza.crear_filtro("2026-11-29 09:00", "2026-11-29 11:00"), ejecutar=True)
    assert filas == {"paradas": 3, "rutas": 2, "alertas": 2, "lecturas": 3, "reportes_campo": 2}
    for tabla in INTOCABLES:
        assert conteos(datos)[tabla] == antes[tabla]


def test_ejecutar_pide_confirmacion(datos, capsys):
    antes = conteos(datos)
    assert limpieza.main([*RANGO, "--codigo", "PROTO-UTP", "--ejecutar"], engine=datos,
                         preguntar=lambda _: "no") == 0
    assert conteos(datos) == antes
    assert "Cancelado" in capsys.readouterr().out
    assert limpieza.main([*RANGO, "--codigo", "PROTO-UTP", "--ejecutar"], engine=datos,
                         preguntar=lambda _: "si") == 0
    assert conteos(datos)["lecturas"] == antes["lecturas"] - 2
    assert "Filas afectadas" in capsys.readouterr().out


def test_fecha_sola_incluye_todo_el_dia(datos):
    filas = limpieza.limpiar(datos, limpieza.crear_filtro("2026-11-29", "2026-11-29", "PROTO-UTP"))
    # Todo el 29: 4 lecturas, 2 alertas, 2 reportes, rutas pendientes con PROTO (09:15 y 13:00).
    assert filas == {"paradas": 3, "rutas": 2, "alertas": 2, "lecturas": 4, "reportes_campo": 2}


def test_hasta_con_minuto_es_inclusivo():
    filtro = limpieza.crear_filtro("2026-11-29 09:00", "2026-11-29 11:00")
    assert filtro.desde == lima(9) and filtro.hasta == lima(11, 1)
    assert limpieza.crear_filtro("2026-11-29T09:00:00", "2026-11-29T09:00:30").hasta == \
        datetime(2026, 11, 29, 9, 0, 31, tzinfo=LIMA)


@pytest.mark.parametrize("desde, hasta", [("2026-11-29 11:00", "2026-11-29 09:00"), ("ayer", "2026-11-29"),
                                          ("2026-13-01", "2026-11-29")])
def test_filtros_invalidos(desde, hasta):
    with pytest.raises(limpieza.FiltroInvalido):
        limpieza.crear_filtro(desde, hasta)


def test_codigo_inexistente_da_error(datos):
    assert limpieza.main([*RANGO, "--codigo", "NO-EXISTE"], engine=datos) == 1


def test_ejecutar_y_dry_run_son_excluyentes(datos):
    with pytest.raises(SystemExit):
        limpieza.main([*RANGO, "--dry-run", "--ejecutar"], engine=datos)
