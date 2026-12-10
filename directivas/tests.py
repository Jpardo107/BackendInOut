from datetime import date, timedelta
from io import BytesIO

from django.core import mail
from django.core.management import call_command
from django.utils import timezone
from rest_framework.test import APITestCase

from instalacion.models import Instalacion
from user.models import Cargo, Usuario

from .excel import exportar
from .models import AvisoEnviado, Directiva, DirectivaGuardia
from .schema import calcular_progreso, rut_valido, validar


class SchemaTests(APITestCase):
    def test_rut(self):
        self.assertTrue(rut_valido("96.728.490-4"))
        self.assertTrue(rut_valido("23.671.781-K"))
        self.assertFalse(rut_valido("12.345.678-0"))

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
