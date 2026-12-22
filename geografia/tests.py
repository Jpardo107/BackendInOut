"""Pruebas sin red: las fuentes externas se simulan con geometrías mínimas, marcadas como datos de prueba."""
import io
import json
import zipfile
from unittest import mock

import shapefile
from django.test import TestCase, override_settings
from rest_framework.test import APITestCase

from instalacion.models import Instalacion
from user.models import Cargo, Usuario

from . import servicios
from .geo import normalizar_unidad, preparar_poligono
from .importadores.archivos import ArchivoCuadrantes, ArchivoServicios
from .importadores.base import ErrorImportacion, aplicar_registros
from .importadores.oficiales import CuartelesBomberos
from .models import CuadrantePolicial, EstadoVerificacion, FuenteGeografica, ServicioEmergencia
from .reportes import generar


def cuadrado(lon, lat, lado=0.01):
    return {"type": "Polygon", "coordinates": [[[lon, lat], [lon + lado, lat], [lon + lado, lat + lado], [lon, lat + lado], [lon, lat]]]}


def crear_cuadrante(fuente, clave, numero, lon, lat, unidad="7MA. COM. RENCA"):
    geometria, simple, (minx, miny, maxx, maxy), (clat, clon) = preparar_poligono(cuadrado(lon, lat))
    return CuadrantePolicial.objects.create(
        fuente=fuente, clave_externa=clave, numero=numero, comuna="Renca", region_codigo="13", unidad=unidad,
        geometria=geometria, geometria_simplificada=simple, min_lon=minx, min_lat=miny, max_lon=maxx, max_lat=maxy,
        centro_lat=clat, centro_lon=clon,
    )


def crear_servicio(fuente, clave, nombre, categoria, lat, lon, **extra):
    return ServicioEmergencia.objects.create(fuente=fuente, clave_externa=clave, nombre=nombre, institucion="Prueba",
                                             categoria=categoria, latitud=lat, longitud=lon, region_codigo="13", **extra)


class BaseGeo(TestCase):
    def setUp(self):
        self.fuente = FuenteGeografica.objects.create(clave="prueba", nombre="Fuente de prueba", institucion="Pruebas", tipo="manual")
        # Dos cuadrantes contiguos: el límite común está en lon -70.73.
        self.c34 = crear_cuadrante(self.fuente, "34", "34", -70.74, -33.41)
        self.c35 = crear_cuadrante(self.fuente, "35", "35", -70.73, -33.41)
        self.com_renca = crear_servicio(self.fuente, "com", "7MA. COM. RENCA", "carabineros", -33.37, -70.725, subcategoria="comisaria")
        self.subcom = crear_servicio(self.fuente, "sub", "SCOM. LO VELASQUEZ", "carabineros", -33.402, -70.733, subcategoria="subcomisaria")
        self.sar = crear_servicio(self.fuente, "sar", "SAR Bicentenario", "salud", -33.40, -70.72, subcategoria="sar",
                                  atencion_urgencia=True, telefono="226425579")
        self.cesfam = crear_servicio(self.fuente, "cesfam", "CESFAM sin urgencia", "salud", -33.401, -70.721, subcategoria="cesfam",
                                     atencion_urgencia=False)


class UbicacionTests(BaseGeo):
    def test_punto_dentro_de_un_cuadrante(self):
        r = servicios.ubicar_cuadrante(-33.405, -70.735)
        self.assertEqual(r["estado"], "unico")
        self.assertEqual(r["cuadrantes"][0]["numero"], "34")

    def test_punto_en_el_limite_pide_validacion(self):
        r = servicios.ubicar_cuadrante(-33.405, -70.73)
        self.assertEqual(r["estado"], "limite")
        self.assertEqual({c["numero"] for c in r["cuadrantes"]}, {"34", "35"})

    def test_sin_cobertura_no_asigna_el_mas_cercano(self):
        r = servicios.ubicar_cuadrante(-33.30, -70.60)
        self.assertEqual(r["estado"], "sin_cobertura")
        self.assertEqual(r["cuadrantes"], [])

    def test_jurisdiccional_distinta_de_la_mas_cercana(self):
        self.assertEqual(servicios.unidad_jurisdiccional(self.c34), self.com_renca)
        self.assertEqual(servicios.cuartel_mas_cercano(-33.405, -70.735), self.subcom)

    def test_normalizacion_de_unidades(self):
        self.assertEqual(normalizar_unidad("7ma. Comisaría Renca"), normalizar_unidad("7MA. COM. RENCA"))

    def test_urgencias_solo_si_la_fuente_lo_acredita(self):
        grupos = {g["clave"]: g for g in servicios.servicios_cercanos(-33.405, -70.735, 5)}
        nombres = [s["nombre"] for s in grupos["urgencia"]["servicios"]]
        self.assertIn("SAR Bicentenario", nombres)
        self.assertNotIn("CESFAM sin urgencia", nombres)

    def test_telefono_faltante_no_se_inventa(self):
        datos = servicios.serializar_servicio(self.subcom)
        self.assertEqual(datos["telefono"], "Pendiente de verificación")
        self.assertFalse(datos["telefono_verificado"])


class ImportacionTests(BaseGeo):
    def test_correccion_manual_no_se_sobrescribe(self):
        self.sar.telefono = "229999999"
        self.sar.campos_bloqueados = ["telefono"]
        self.sar.save()
        registro = {"clave_externa": "sar", "nombre": "SAR Bicentenario", "telefono": "226425579"}
        resumen = aplicar_registros(ServicioEmergencia, self.fuente, [registro], desactivar_faltantes=False)
        self.sar.refresh_from_db()
        self.assertEqual(self.sar.telefono, "229999999")
        self.assertEqual(self.sar.estado_verificacion, EstadoVerificacion.CONFLICTO)
        self.assertEqual(self.sar.valores_fuente_pendientes, {"telefono": "226425579"})
        self.assertEqual(resumen["conflictos"], 1)

    def test_lo_que_no_viene_queda_desactualizado_no_se_borra(self):
        aplicar_registros(ServicioEmergencia, self.fuente, [{"clave_externa": "sar", "nombre": "SAR Bicentenario"}])
        self.subcom.refresh_from_db()
        self.assertEqual(self.subcom.estado_verificacion, EstadoVerificacion.DESACTUALIZADO)
        self.assertFalse(self.subcom.activo)

    def test_fuente_caida_conserva_datos(self):
        antes = ServicioEmergencia.objects.count()
        with mock.patch("geografia.importadores.oficiales.descargar", side_effect=ErrorImportacion("caída")):
            with self.assertRaises(ErrorImportacion):
                CuartelesBomberos(url="https://ejemplo.invalido/bomberos.zip").ejecutar()
        self.assertEqual(ServicioEmergencia.objects.count(), antes)
        self.assertEqual(FuenteGeografica.objects.get(clave="bomberos-catastro-2025").estado_importacion, "error")

    def test_shapefile_bomberos(self):
        contenido = io.BytesIO()
        shp, shx, dbf = io.BytesIO(), io.BytesIO(), io.BytesIO()
        with shapefile.Writer(shp=shp, shx=shx, dbf=dbf, shapeType=shapefile.POINT) as w:
            for campo in ("REGION", "CUERPO", "DIRECCION", "TIPOLOGIA_", "ESTADO_CUA", "N_COMPA"):
                w.field(campo, "C")
            w.field("LATITUD", "N", decimal=8)
            w.field("LONGITUD", "N", decimal=8)
            w.point(-70.7, -33.4)
            w.record("Región Metropolitana De Santiago", "Santiago", "Calle Prueba 1", "Cuartel de Bomberos", "Operativa", "CB-21", -33.4, -70.7)
        with zipfile.ZipFile(contenido, "w") as z:
            z.writestr("b.shp", shp.getvalue())
            z.writestr("b.shx", shx.getvalue())
            z.writestr("b.dbf", dbf.getvalue())
        imp = CuartelesBomberos(contenido=contenido.getvalue())
        imp.minimo_registros = 1
        resultado = imp.ejecutar()
        self.assertEqual(resultado["creados"], 1)
        s = ServicioEmergencia.objects.get(categoria="bomberos")
        self.assertEqual((s.region_codigo, s.telefono_emergencia, s.telefono), ("13", "132", ""))

    def test_carga_csv_de_servicios_queda_pendiente(self):
        csv = "nombre,categoria,latitud,longitud,telefono,direccion\nBase SAMU Prueba,samu,-33.45,-70.66,,Calle 1\nSin coordenadas,samu,,,,\n"
        imp = ArchivoServicios("samu.csv", csv.encode(), "samu", "archivo-samu-prueba", "SAMU prueba", "SAMU")
        resultado = imp.ejecutar()
        self.assertEqual(resultado["creados"], 1)
        self.assertEqual(resultado["filas_rechazadas"], [3])
        s = ServicioEmergencia.objects.get(categoria="samu")
        self.assertEqual((s.estado_verificacion, s.telefono_emergencia), (EstadoVerificacion.PENDIENTE, "131"))

    def test_carga_geojson_de_cuadrantes(self):
        datos = {"type": "FeatureCollection", "features": [
            {"type": "Feature", "geometry": cuadrado(-70.6, -33.5), "properties": {"CUA_CODIGO": "X1", "NUM_CUAD": "9", "COMUNA": "SANTIAGO", "COM_CODIGO": "13101"}}]}
        resultado = ArchivoCuadrantes("c.geojson", json.dumps(datos).encode(), "archivo-cuadrantes-prueba", "Prueba", vigencia="2026").ejecutar()
        self.assertEqual(resultado["creados"], 1)
        c = CuadrantePolicial.objects.get(codigo_oficial="X1")
        self.assertEqual((c.region_codigo, c.comuna, c.vigencia), ("13", "Santiago", "2026"))


@override_settings(ACCESO_DIRECTIVAS=["coord", "sup"])
class ApiTests(APITestCase):
    def setUp(self):
        BaseGeo.setUp(self)
        self.admin = Usuario.objects.create_user("coord", "x", nombres="Co", apellidos="Ord", rut="1-9", email="c@inout.cl",
                                                 cargo=Cargo.objects.create(nombre="Coordinador de operaciones"))
        self.sup = Usuario.objects.create_user("sup", "x", nombres="Su", apellidos="P", rut="2-7", email="s@inout.cl",
                                               cargo=Cargo.objects.create(nombre="Supervisor"))
        self.inst = Instalacion.objects.create(nombre="JR Lo Boza", direccion="Camino Lo Boza 8410", comuna="Renca",
                                               nombre_contacto="x", correo_contacto="a@b.cl", telefono_contacto="1")

    def test_endpoints_requieren_sesion(self):
        self.assertEqual(self.client.get("/api/geography/quadrants/locate/?lat=-33.4&lon=-70.7").status_code, 401)

    def test_solo_usuarios_autorizados(self):
        rrhh = Usuario.objects.create_user("rh", "x", nombres="R", apellidos="H", rut="4-3", email="r@inout.cl",
                                           cargo=Cargo.objects.create(nombre="RRHH"))
        self.client.force_authenticate(rrhh)
        self.assertEqual(self.client.get("/api/geography/installations/").status_code, 200)
        otro = Usuario.objects.create_user("otro", "x", nombres="O", apellidos="T", rut="3-5", email="o@inout.cl",
                                           cargo=Cargo.objects.get(nombre="Supervisor"))
        self.client.force_authenticate(otro)
        self.assertEqual(self.client.get("/api/geography/installations/").status_code, 403)
        self.assertEqual(self.client.get("/api/geography/config/").status_code, 403)

    def test_solo_admin_modifica(self):
        self.client.force_authenticate(self.sup)
        r = self.client.patch(f"/api/geography/emergency-services/{self.subcom.id}/", {"telefono": "222222222"}, format="json")
        self.assertEqual(r.status_code, 403)

    def test_validacion_de_parametros(self):
        self.client.force_authenticate(self.sup)
        self.assertEqual(self.client.get("/api/geography/quadrants/locate/?lat=10&lon=10").status_code, 400)
        self.assertEqual(self.client.get("/api/geography/quadrants/").status_code, 400)
        self.assertEqual(self.client.get("/api/geography/emergency-services/nearby/?lat=-33.4&lon=-70.7&radio=7").status_code, 400)

    def test_flujo_instalacion_validacion_directiva_e_informes(self):
        self.client.force_authenticate(self.admin)
        r = self.client.post(f"/api/geography/installations/{self.inst.id}/analyze/",
                             {"latitud": -33.405, "longitud": -70.73, "radio_km": 5}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["ubicacion"]["estado"], "limite")
        self.assertIsNone(r.json()["cuadrante"])
        self.assertEqual(r.json()["unidad_jurisdiccional"]["nombre"], "7MA. COM. RENCA")

        r = self.client.post(f"/api/geography/installations/{self.inst.id}/validate/", {"cuadrante": self.c34.id}, format="json")
        self.assertEqual(r.json()["cuadrante"]["numero"], "34")
        self.assertIsNotNone(r.json()["validado_en"])
        # Un cuadrante que no es candidato se rechaza.
        otro = crear_cuadrante(self.fuente, "99", "99", -70.5, -33.2)
        r = self.client.post(f"/api/geography/installations/{self.inst.id}/validate/", {"cuadrante": otro.id}, format="json")
        self.assertEqual(r.status_code, 400)

        r = self.client.post(f"/api/geography/installations/{self.inst.id}/apply-directiva/", format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["general"]["cuadrante"], "34")
        self.assertEqual(r.json()["externa"]["salud"]["telefono"], "226425579")

        for formato, firma in {"pdf": b"%PDF", "png": b"\x89PNG", "xlsx": b"PK", "docx": b"PK", "geojson": b"{", "kml": b"<?xml"}.items():
            r = self.client.post("/api/geography/reports/generate/", {"instalacion": self.inst.id, "formato": formato}, format="json")
            self.assertEqual(r.status_code, 200, (formato, r.content[:200]))
            self.assertTrue(r.content.startswith(firma), formato)

    def test_edicion_manual_auditada_y_restaurable(self):
        self.client.force_authenticate(self.admin)
        r = self.client.patch(f"/api/geography/emergency-services/{self.subcom.id}/", {"telefono": "227000000"}, format="json")
        self.assertEqual(r.json()["telefono"], "227000000")
        historial = self.client.get("/api/geography/admin/history/?modelo=ServicioEmergencia").json()["results"]
        self.client.post(f"/api/geography/admin/history/{historial[0]['id']}/restore/")
        self.subcom.refresh_from_db()
        self.assertEqual(self.subcom.telefono, "")


class InformeSinCoordenadasTests(TestCase):
    def test_exige_coordenadas(self):
        with self.assertRaises(ValueError):
            generar("pdf", {"latitud": None}, [])


class LargosTests(TestCase):
    def test_textos_largos_se_recortan_al_importar(self):
        from .importadores.base import ajustar_largos

        datos = ajustar_largos(ServicioEmergencia, {"subcategoria": "x" * 200, "latitud": -33.4})
        self.assertEqual(len(datos["subcategoria"]), 60)
        self.assertEqual(datos["latitud"], -33.4)

    def test_definiciones_de_fuentes_caben_en_sus_campos(self):
        from .constantes import FUENTES

        for clave, definicion in FUENTES.items():
            for campo in FuenteGeografica._meta.fields:
                valor = definicion.get(campo.name)
                if isinstance(valor, str) and getattr(campo, "max_length", None):
                    self.assertLessEqual(len(valor), campo.max_length, f"{clave}.{campo.name}")


class CarabinerosCLTests(TestCase):
    def test_lee_unidades_de_la_pagina_oficial(self):
        from .importadores.oficiales import unidades_carabineros_cl

        datos = '{"state":{"results":[{"id":531,"name":"7 Comisaría Renca","type":"comisaria","phone":"22 9223980",' \
                '"quadrant":null,"comuna":"Renca","latitude":-33.40,"longitude":-70.70}],"totalDocs":1}}'
        escapado = json.dumps(datos)[1:-1]
        html = f'<script>self.__next_f.push([1,"{escapado}"])</script>'
        unidades = unidades_carabineros_cl(html)
        self.assertEqual(unidades[0]["phone"], "22 9223980")
        self.assertEqual(unidades[0]["name"], "7 Comisaría Renca")

    def test_formato_desconocido_falla_sin_tocar_datos(self):
        from .importadores.oficiales import unidades_carabineros_cl

        with self.assertRaises(ErrorImportacion):
            unidades_carabineros_cl("<html>sin datos</html>")

    def test_sitio_inaccesible_usa_la_copia_del_repositorio(self):
        from .importadores import oficiales

        with mock.patch.object(oficiales, "descargar", side_effect=ErrorImportacion("Connection refused")):
            imp = oficiales.UnidadesCarabinerosCL()
            fuente = oficiales.obtener_fuente("carabineros-unidades")
            _, registros = imp.obtener(fuente)
        self.assertGreater(len(registros), 300)
        self.assertIn("copia del", imp.origen)


class MutualTests(TestCase):
    """La mutual «más cercana» es la más cercana entre las que están atendiendo en ese momento."""

    def setUp(self):
        from . import mutual

        self.m = mutual
        fuente = FuenteGeografica.objects.create(clave="mut", nombre="Mutual", institucion="Pruebas", tipo="manual")
        # Centro de barrio a 1 km, solo días hábiles; hospital 24 h a ~8 km; un centro de otra mutual muy cerca.
        self.barrio = crear_servicio(fuente, "b", "Mutual de Seguridad · Renca", "mutualidad", -33.41, -70.72,
                                     horario_semanal={"lun_vie": "08:00-20:00", "sab": "09:00-13:00", "dom": ""})
        self.hospital = crear_servicio(fuente, "h", "Hospital Clínico Mutual de Seguridad", "mutualidad", -33.457, -70.70,
                                       atiende_24h=True)
        crear_servicio(fuente, "o", "Otra mutualidad", "mutualidad", -33.401, -70.721, atiende_24h=True)
        self.lat, self.lon = -33.40, -70.72

    def _ahora(self, *args):
        from datetime import datetime

        return self.m.resumen(self.lat, self.lon, datetime(*args, tzinfo=self.m.ZONA_CHILE))["ahora"]["nombre"]

    def test_horario_habil_noche_fin_de_semana_y_festivo(self):
        self.assertEqual(self._ahora(2026, 12, 22, 11, 0), self.barrio.nombre)      # martes 11:00
        self.assertEqual(self._ahora(2026, 12, 22, 21, 30), self.hospital.nombre)   # martes de noche
        self.assertEqual(self._ahora(2026, 12, 26, 10, 0), self.barrio.nombre)      # sábado en la mañana
        self.assertEqual(self._ahora(2026, 12, 26, 23, 0), self.hospital.nombre)    # sábado de noche
        self.assertEqual(self._ahora(2026, 12, 27, 11, 0), self.hospital.nombre)    # domingo
        self.assertEqual(self._ahora(2026, 12, 25, 11, 0), self.hospital.nombre)    # Navidad (festivo, viernes)
        self.assertEqual(self._ahora(2027, 3, 26, 11, 0), self.hospital.nombre)     # Viernes Santo 2027

    def test_referencias_para_la_directiva_y_otra_mutualidad_excluida(self):
        r = self.m.resumen(self.lat, self.lon)
        self.assertEqual(r["habil"]["nombre"], self.barrio.nombre)
        self.assertEqual(r["fuera_horario"]["nombre"], self.hospital.nombre)
        self.assertEqual(r["centros"], 2)

    def test_turno_que_cruza_medianoche_y_validacion(self):
        from datetime import datetime

        from rest_framework.exceptions import ValidationError

        self.barrio.horario_semanal = {"lun_vie": "20:00-08:00"}
        self.barrio.save()
        self.assertTrue(self.m.atiende(self.barrio, datetime(2026, 12, 23, 2, 0, tzinfo=self.m.ZONA_CHILE)))
        self.assertFalse(self.m.atiende(self.barrio, datetime(2026, 12, 23, 12, 0, tzinfo=self.m.ZONA_CHILE)))
        self.assertEqual(self.m.validar_horario({"sab": " 09:00-13:00 ", "dom": ""}), {"sab": "09:00-13:00", "dom": ""})
        with self.assertRaises(ValidationError):
            self.m.validar_horario({"lun_vie": "8 a 20"})
        with self.assertRaises(ValidationError):
            self.m.validar_horario({"martes": "08:00-20:00"})
