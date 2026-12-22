from datetime import date, timedelta
from io import BytesIO

from django.core import mail
from django.core.management import call_command
from unittest import mock

from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from instalacion.models import Instalacion
from user.models import Cargo, Usuario

from .excel import exportar
from geografia.models import FuenteGeografica, PerfilEmergenciaInstalacion, ServicioEmergencia
from geografia.tests import crear_cuadrante

from .models import AvisoEnviado, Directiva, DirectivaGuardia, ProtocoloDirectiva
from .schema import calcular_progreso, rut_valido, validar


class SchemaTests(APITestCase):
    def test_rut(self):
        self.assertTrue(rut_valido("96.728.490-4"))
        self.assertTrue(rut_valido("23.671.781-K"))
        self.assertFalse(rut_valido("12.345.678-0"))

    def test_chalecos_spd_desde_elementos_defensivos(self):
        from .schema import chalecos_spd
        texto = ("02 chalecos anticorte color negro, N° de serie 2177645-242 y 2177645 - 243, poliza 01-11-009162, "
                 "certificado 2177645-A, otro 2177645-242, teléfono 912345678-1234")
        self.assertEqual(chalecos_spd({"servicio": {"elementos_defensivos": texto}}), ["2177645-242", "2177645-243"])
        self.assertEqual(chalecos_spd({}), [])

    def test_region_y_comuna_solas_no_son_avance(self):
        # Se autocompletan desde la instalación: solas dejan la directiva en 0% (antes figuraba con 2%).
        solo_auto = {"general": {"region": "Metropolitana de Santiago", "comuna": "Renca"}}
        self.assertEqual(calcular_progreso(solo_auto, [])["total"], 0)
        con_dato = {"general": {**solo_auto["general"], "fecha_inicio": "01-03-2027"}}
        progreso = calcular_progreso(con_dato, [])
        self.assertEqual(progreso["bloques"][0]["completados"], 3)
        self.assertGreater(progreso["total"], 0)

    def test_progreso_y_validacion(self):
        datos = {"general": {"fecha_inicio": "01-03-2027", "tel_principal": "2234"},
                 "sistemas": {"alarmas_externalizado": "No"},
                 "vulnerabilidades": [{"vulnerabilidad": "Muro bajo", "medida": ""}]}
        progreso = calcular_progreso(datos, [])
        general = progreso["bloques"][0]
        self.assertEqual((general["completados"], general["total"]), (2, 17))
        # La empresa de monitoreo no se exige si el monitoreo no está externalizado.
        self.assertEqual(progreso["bloques"][6]["total"], 5)
        self.assertEqual(progreso["bloques"][5]["avance"], 0)
        problemas = {p["campo"] for p in validar(datos, [])}
        self.assertEqual(problemas, {"tel_principal"})


@override_settings(ACCESO_DIRECTIVAS=["sup"])
class DirectivaApiTests(APITestCase):
    def setUp(self):
        cargo = Cargo.objects.create(nombre="Supervisor")
        rrhh = Cargo.objects.create(nombre="RRHH")
        self.user = Usuario.objects.create_user("sup", "x", nombres="Carla", apellidos="Soto", rut="1-9",
                                                email="sup@inout.cl", cargo=cargo)
        Usuario.objects.create_user("rh", "x", nombres="R", apellidos="H", rut="2-7", email="rrhh@inout.cl", cargo=rrhh)
        self.inst = Instalacion.objects.create(nombre="Planta Lo Boza", direccion="Camino Lo Boza 8410",
                                               comuna="Renca", nombre_contacto="x", correo_contacto="a@b.cl",
                                               telefono_contacto="1")
        self.client.force_authenticate(self.user)

    def test_flujo_completo(self):
        lista = self.client.get("/api/directivas/fichas/").json()
        self.assertEqual(lista[0]["estado"], "sin_iniciar")

        ficha = self.client.post("/api/directivas/fichas/", {"instalacion": self.inst.id}, format="json").json()
        self.assertEqual(ficha["supervisor"], self.user.id)

        respuesta = self.client.patch(f"/api/directivas/fichas/{ficha['id']}/",
                                      {"datos": {"externa": {"bomberos": {"nombre": "21ª Compañía"}}}}, format="json")
        self.assertEqual(respuesta.status_code, 200)
        self.client.patch(f"/api/directivas/fichas/{ficha['id']}/",
                          {"datos": {"externa": {"bomberos": {"telefono": "226412976"}}}}, format="json")
        directiva = Directiva.objects.get()
        self.assertEqual(directiva.datos["externa"]["bomberos"], {"nombre": "21ª Compañía", "telefono": "226412976"})
        self.assertTrue(directiva.actividad.exists())

        self.client.post(f"/api/directivas/fichas/{ficha['id']}/copiado/", {"campos": ["general.calle"]}, format="json")
        self.assertEqual(Directiva.objects.get().copiados, ["general.calle"])
        self.assertEqual(self.client.get("/api/directivas/fichas/").json()[0]["estado"], "en_curso")

    def test_alertas_y_avisos(self):
        directiva = Directiva.objects.create(instalacion=self.inst, supervisor=self.user)
        hoy = timezone.localdate()
        guardia = DirectivaGuardia.objects.create(directiva=directiva, nombres="Gabriel", apellidos="Morales",
                                                  rut="18.064.230-7", os10_vencimiento=hoy + timedelta(days=12))
        DirectivaGuardia.objects.create(directiva=directiva, nombres="Lejano", os10_vencimiento=hoy + timedelta(days=200))
        datos = self.client.get("/api/directivas/alertas/").json()
        self.assertEqual(len(datos["alertas"]), 1)
        self.assertEqual(datos["alertas"][0]["umbral"], 15)
        self.assertEqual(datos["resumen"]["criticos"], 1)

        call_command("enviar_alertas_directivas")
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(set(mail.outbox[0].to), {"sup@inout.cl", "rrhh@inout.cl"})
        call_command("enviar_alertas_directivas")
        self.assertEqual(AvisoEnviado.objects.count(), 1)

        respuesta = self.client.post("/api/directivas/alertas/",
                                     {"referencia": f"guardia:{guardia.id}", "documento": "os10"}, format="json")
        self.assertEqual(respuesta.status_code, 200)
        self.assertIn("os10", DirectivaGuardia.objects.get(pk=guardia.id).renovaciones)

    def test_excel_ida_y_vuelta(self):
        directiva = Directiva.objects.create(instalacion=self.inst, supervisor=self.user, datos={
            "general": {"calle": "Camino Lo Boza", "fecha_inicio": "01-03-2017"},
            "externa": {"salud": {"nombre": "SAR", "distancia": "1.5"}},
            "vulnerabilidades": [{"vulnerabilidad": "Muro", "medida": "Ronda"}],
        })
        DirectivaGuardia.objects.create(directiva=directiva, rut="18.064.230-7", nombres="Belgica",
                                        os10_vencimiento=date(2028, 10, 7))
        contenido = exportar(directiva)
        otra = Directiva.objects.create(instalacion=Instalacion.objects.create(
            nombre="Otra", direccion="x", comuna="x", nombre_contacto="x", correo_contacto="a@b.cl", telefono_contacto="1"))
        archivo = BytesIO(contenido)
        archivo.name = "p.xlsx"
        respuesta = self.client.post(f"/api/directivas/fichas/{otra.id}/importar-excel/", {"archivo": archivo})
        self.assertEqual(respuesta.status_code, 200, respuesta.content)
        otra.refresh_from_db()
        self.assertEqual(otra.datos["general"]["calle"], "Camino Lo Boza")
        self.assertEqual(otra.datos["externa"]["salud"]["nombre"], "SAR")
        self.assertEqual(otra.datos["vulnerabilidades"], [{"vulnerabilidad": "Muro", "medida": "Ronda"}])
        self.assertEqual(otra.guardias.get().os10_vencimiento, date(2028, 10, 7))

    def test_acceso_restringido(self):
        # Cualquier usuario que entra al admin tiene acceso (RR.HH., coordinadores, supervisores superusuarios).
        rrhh = Usuario.objects.get(username="rh")
        self.client.force_authenticate(rrhh)
        self.assertEqual(self.client.get("/api/directivas/fichas/").status_code, 200)
        self.assertEqual(self.client.get("/api/userinfo/").json()["acceso_directivas"], True)
        jefe = Usuario.objects.create_user("jefe", "x", nombres="J", apellidos="S", rut="4-3", email="j@inout.cl",
                                           cargo=Cargo.objects.get(nombre="Supervisor"), is_superuser=True)
        self.client.force_authenticate(jefe)
        self.assertEqual(self.client.get("/api/directivas/fichas/").status_code, 200)
        # Un supervisor sin superusuario (no entra al admin) y fuera de ACCESO_DIRECTIVAS queda fuera.
        otro = Usuario.objects.create_user("otro", "x", nombres="O", apellidos="T", rut="3-5", email="o@inout.cl",
                                           cargo=Cargo.objects.get(nombre="Supervisor"))
        self.client.force_authenticate(otro)
        self.assertEqual(self.client.get("/api/directivas/fichas/").status_code, 403)
        self.assertEqual(self.client.get("/api/directivas/schema/").status_code, 403)
        # El resumen del panel general sí está disponible para cualquier usuario del admin.
        resumen = self.client.get("/api/directivas/resumen/").json()
        self.assertEqual(resumen["estados"]["sin_iniciar"], 1)
        self.client.force_authenticate(self.user)
        self.assertEqual(self.client.get("/api/userinfo/").json()["acceso_directivas"], True)

    def test_acceso_por_rut(self):
        with override_settings(ACCESO_DIRECTIVAS=["175119426"]):
            jaime = Usuario.objects.create_user("JaimeP", "x", nombres="Jaime", apellidos="Pardo", rut="17.511.942-6",
                                                email="j@inout.cl")
            self.client.force_authenticate(jaime)
            self.assertEqual(self.client.get("/api/directivas/fichas/").status_code, 200)

    def test_notas_correo_y_territorio(self):
        ficha = self.client.post("/api/directivas/fichas/", {"instalacion": self.inst.id}, format="json").json()
        self.assertEqual(ficha["supervisor_correo"], "sup@inout.cl")
        url = f"/api/directivas/fichas/{ficha['id']}/"
        self.client.patch(url, {"notas": {"general.calle": "Confirmar con el cliente", "general.numero": "x"}}, format="json")
        datos = self.client.patch(url, {"notas": {"general.numero": ""}, "comentario": "Cliente pide visita"}, format="json").json()
        self.assertEqual(datos["notas"], {"general.calle": "Confirmar con el cliente"})
        self.assertEqual(datos["comentario"], "Cliente pide visita")
        self.client.patch(url, {"notas": {"bloque.lugar": "Falta medir el terreno"}}, format="json")
        fila = self.client.get("/api/directivas/fichas/").json()[0]
        self.assertEqual((fila["notas"], fila["comentario"]), (2, "Cliente pide visita"))
        self.assertEqual(fila["notas_bloques"], {"lugar": "Falta medir el terreno"})

    def test_sincroniza_con_el_mapa(self):
        fuente = FuenteGeografica.objects.create(clave="prueba", nombre="Prueba", institucion="P", tipo="manual")
        c34 = crear_cuadrante(fuente, "34", "34", -70.74, -33.41)
        bomberos = ServicioEmergencia.objects.create(fuente=fuente, clave_externa="b", nombre="21 Compañía Bomberos Renca",
                                                     institucion="B", categoria="bomberos", latitud=-33.4, longitud=-70.72)
        PerfilEmergenciaInstalacion.objects.create(instalacion=self.inst, latitud=-33.405, longitud=-70.735,
                                                   servicios=[{"servicio": bomberos.id, "grupo": "bomberos", "incluir": True}])
        ficha = self.client.post("/api/directivas/fichas/", {"instalacion": self.inst.id}, format="json").json()
        self.client.patch(f"/api/directivas/fichas/{ficha['id']}/", {"datos": {
            "general": {"cuadrante": "N° 34", "tel_cuadrante": "9 1234 5678"},
            "externa": {"bomberos": {"nombre": "21ª Compañía Bomberos Renca", "telefono": "226412976"},
                        "pdi": {"nombre": "BICRIM Renca", "telefono": "227080000"}},
        }}, format="json")
        c34.refresh_from_db()
        bomberos.refresh_from_db()
        perfil = PerfilEmergenciaInstalacion.objects.get(instalacion=self.inst)
        self.assertEqual(c34.telefono, "912345678")
        self.assertEqual(perfil.cuadrante, c34)
        self.assertEqual(bomberos.telefono, "226412976")
        self.assertEqual([c["nombre"] for c in perfil.contactos], ["BICRIM Renca"])

        # Un cuadrante que la fuente oficial aún no publica queda como contacto de la ficha.
        self.client.patch(f"/api/directivas/fichas/{ficha['id']}/", {"datos": {"general": {"cuadrante": "77"}}}, format="json")
        perfil.refresh_from_db()
        self.assertIn("Cuadrante 77", [c["etiqueta"] for c in perfil.contactos])

    def test_respaldo_pdf(self):
        directiva = Directiva.objects.create(
            instalacion=self.inst, datos={"general": {"calle": "Av. <Prueba> & Cía"}, "vulnerabilidades": [
                {"vulnerabilidad": "Muro bajo", "medida": "Ronda"}]},
            notas={"general.calle": "Confirmar numeración"}, ley_anterior=True, chalecos_anticorte=True,
            chalecos_series=["CH-1"])
        DirectivaGuardia.objects.create(directiva=directiva, rut="11.111.111-1", nombres="Ana", apellidos="Soto")
        respuesta = self.client.get(f"/api/directivas/fichas/{directiva.id}/pdf/")
        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(respuesta["Content-Type"], "application/pdf")
        self.assertTrue(respuesta.content.startswith(b"%PDF-"))
        self.assertIn("attachment", respuesta["Content-Disposition"])

    @mock.patch("directivas.views.r2_storage")
    def test_protocolos_pdf(self, r2):
        r2.generate_signed_url.return_value = "https://r2/firmada"
        directiva = Directiva.objects.create(instalacion=self.inst)
        url = f"/api/directivas/fichas/{directiva.id}/protocolos/"
        malo = BytesIO(b"hola")
        malo.name = "x.pdf"
        self.assertEqual(self.client.post(url, {"archivos": [malo]}).status_code, 400)
        pdf = BytesIO(b"%PDF-1.4 prueba")
        pdf.name = "Protocolo emergencias.pdf"
        respuesta = self.client.post(url, {"archivos": [pdf]})
        self.assertEqual(respuesta.status_code, 201, respuesta.content)
        protocolo = ProtocoloDirectiva.objects.get()
        self.assertEqual(protocolo.nombre, "Protocolo emergencias.pdf")
        self.assertEqual(self.client.get(f"{url}{protocolo.id}/").json()["url"], "https://r2/firmada")
        self.assertEqual(self.client.delete(f"{url}{protocolo.id}/").status_code, 204)
        self.assertFalse(ProtocoloDirectiva.objects.exists())
        directorio = BytesIO(b"%PDF-1.4 directorio")
        directorio.name = "Directorio SPD.pdf"
        respuesta = self.client.post(url, {"archivos": [directorio], "tipo": "directorio"})
        self.assertEqual(respuesta.status_code, 201, respuesta.content)
        self.assertEqual(respuesta.json()[0]["tipo"], "directorio")
        otro = BytesIO(b"%PDF-1.4 x")
        otro.name = "x.pdf"
        self.assertEqual(self.client.post(url, {"archivos": [otro], "tipo": "foto"}).status_code, 400)


@override_settings(ACCESO_DIRECTIVAS=["sup"], INFORMACIONES_FROM_EMAIL="informaciones@inout.cl",
                   EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class InformeTests(APITestCase):
    def setUp(self):
        cargo = Cargo.objects.create(nombre="Supervisor")
        self.user = Usuario.objects.create_user("sup", "x", nombres="Carla", apellidos="Soto", rut="1-9",
                                                email="sup@inout.cl", cargo=cargo)
        datos = dict(nombre_contacto="x", correo_contacto="a@b.cl", telefono_contacto="1", comuna="Renca")
        self.inst = Instalacion.objects.create(nombre="Planta Lo Boza", direccion="Camino 1", **datos)
        Instalacion.objects.create(nombre="Bodega Sur", direccion="Camino 2", **datos)
        self.client.force_authenticate(self.user)
        self.ficha = self.client.post("/api/directivas/fichas/", {"instalacion": self.inst.id}, format="json").json()

    def url(self):
        return f"/api/directivas/fichas/{self.ficha['id']}/"

    def test_marca_ley_anterior_y_chalecos(self):
        r = self.client.patch(self.url(), {"ley_anterior": True}, format="json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("ley_anterior_vencimiento", r.json())
        r = self.client.patch(self.url(), {"ley_anterior": True, "ley_anterior_vencimiento": "2027-03-31",
                                           "chalecos_anticorte": True, "chalecos_series": []}, format="json")
        self.assertIn("chalecos_series", r.json())
        r = self.client.patch(self.url(), {"ley_anterior": True, "ley_anterior_vencimiento": "2027-03-31",
                                           "chalecos_anticorte": True, "chalecos_series": [" AB-1 ", "ab-1", "", "CD-2"]},
                              format="json")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["chalecos_series"], ["AB-1", "CD-2"])
        fila = next(f for f in self.client.get("/api/directivas/fichas/").json() if f["id"] == self.ficha["id"])
        self.assertTrue(fila["ley_anterior"])
        r = self.client.patch(self.url(), {"chalecos_anticorte": False}, format="json")
        self.assertEqual(r.json()["chalecos_series"], [])

    def test_descarga_y_envio(self):
        self.client.patch(self.url(), {"ley_anterior": True, "ley_anterior_vencimiento": "2030-01-01",
                                       "comentario": "Cliente pide reunión", "notas": {"general.calle": "Revisar número"},
                                       "datos": {"general": {"calle": "Camino Lo Boza", "tel_principal": "123"}}},
                          format="json")
        r = self.client.get("/api/directivas/informe/")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.content.startswith(b"%PDF"))

        self.assertEqual(self.client.post("/api/directivas/informe/", {"correos": []}, format="json").status_code, 400)
        self.assertEqual(self.client.post("/api/directivas/informe/", {"correos": ["malo"]}, format="json").status_code, 400)
        r = self.client.post("/api/directivas/informe/", {"correos": ["gerencia@inout.cl", "Gerencia@inout.cl", "ops@inout.cl"]},
                             format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(len(mail.outbox), 1)
        correo = mail.outbox[0]
        self.assertEqual(correo.to, ["gerencia@inout.cl", "ops@inout.cl"])
        self.assertEqual(correo.attachments[0][2], "application/pdf")
        self.assertIn("Planta Lo Boza", correo.alternatives[0][0])

    def test_dataset(self):
        from .informe import construir_dataset

        self.client.patch(self.url(), {"notas": {"bloque.lugar": "Falta recorrido"},
                                       "datos": {"general": {"calle": "Camino"}}}, format="json")
        ds = construir_dataset(self.user)
        planta = next(i for i in ds["instalaciones"] if i["nombre"] == "Planta Lo Boza")
        self.assertEqual(planta["notas_bloques"], {"2": "Falta recorrido"})
        self.assertIn("Fecha de inicio del servicio", planta["bloques"][0]["faltan"])
        self.assertEqual(next(i for i in ds["instalaciones"] if i["nombre"] == "Bodega Sur")["estado"], "sin_iniciar")

    def test_informe_con_muchas_instalaciones(self):
        """Con decenas de instalaciones los gráficos se dividen por página (antes daba LayoutError)."""
        from .informe import generar_html_correo, informe_pdf

        datos = dict(nombre_contacto="x", correo_contacto="a@b.cl", telefono_contacto="1", comuna="Renca")
        for n in range(70):
            inst = Instalacion.objects.create(nombre=f"Instalación {n:02d}", direccion="Calle", **datos)
            if n % 3 == 0:
                Directiva.objects.create(instalacion=inst, datos={"general": {"calle": "Calle", "numero": str(n)}})
        ds, pdf = informe_pdf(self.user)
        self.assertTrue(pdf.startswith(b"%PDF"))
        self.assertIn("instalaciones sin iniciar", generar_html_correo(ds))
