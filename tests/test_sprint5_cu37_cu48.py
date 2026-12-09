"""Pruebas de los CU37-CU48 (sqlite en memoria + dependencias sustituidas)."""
import math
import unittest
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import numpy as np
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base, get_db
from app.main import app
from app.modules.appointments.models import Cita
from app.modules.auth.dependencies import get_current_user, get_required_tenant_id
from app.modules.medical_records.models import Paciente
from app.modules.sprint5 import algoritmos as A
from app.modules.sprint5 import models as M

P = "/api/v1"
TABLAS = ["clinicas", "roles", "usuarios", "pacientes", "especialidades", "medicos", "citas", "auditoria",
          *[t.__tablename__ for t in (M.PlantillaConsentimiento, M.Consentimiento, M.EntradaSalaEspera,
                                      M.VerificacionIdentidad, M.SignoVital, M.CapturaAnotada, M.MedicionArticular,
                                      M.ConsultaAsincrona, M.AnalisisTos, M.TomaMedicamento, M.RiesgoInasistencia,
                                      M.AlertaEpidemiologica, M.DiagnosticoSemanal, M.IntercambioFhir)]]


def usuario(rol, id_usuario):
    return SimpleNamespace(id_usuario=id_usuario, id_clinica=1, rol=rol, id_rol=None, rol_rel=None)


class Sprint5Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(cls.engine, tables=[Base.metadata.tables[t] for t in TABLAS])
        cls.S = sessionmaker(bind=cls.engine)
        cls.prev = app.dependency_overrides.copy()

        def db():
            s = cls.S()
            try:
                yield s
            finally:
                s.close()

        app.dependency_overrides[get_db] = db
        app.dependency_overrides[get_required_tenant_id] = lambda: 1
        cls.client = TestClient(app)
        with cls.S() as s:
            s.add(Paciente(id_paciente=1, id_clinica=1, id_usuario=10, nombres="Ana", apellidos="Rojas", ci="123",
                           fecha_nacimiento=date(1990, 1, 1), genero="F", telefono="700"))
            s.add(Paciente(id_paciente=2, id_clinica=2, id_usuario=11, nombres="Otro", apellidos="Tenant", ci="999",
                           fecha_nacimiento=date(1990, 1, 1), genero="M", telefono="701"))
            manana = date.today() + timedelta(days=1)
            s.add(Cita(id_cita=1, id_clinica=1, id_paciente=1, id_medico=1, fecha_cita=manana, hora_inicio="08:00",
                       estado="PENDIENTE", fecha_creacion=datetime.now() - timedelta(days=30)))
            s.add(Cita(id_cita=2, id_clinica=1, id_paciente=1, id_medico=1, fecha_cita=manana, hora_inicio="15:00",
                       estado="CONFIRMADA", fecha_creacion=datetime.now()))
            s.commit()

    @classmethod
    def tearDownClass(cls):
        app.dependency_overrides.clear()
        app.dependency_overrides.update(cls.prev)

    def como(self, rol, uid=None):
        uid = uid or {"PACIENTE": 10, "MEDICO": 20, "ADMIN": 30, "RECEPCION": 40}[rol]
        app.dependency_overrides[get_current_user] = lambda: usuario(rol, uid)
        return self.client

    # ---------------- CU37
    def _plantilla(self, tipo="TELECONSULTA"):
        r = self.como("ADMIN").post(f"{P}/consentimientos/plantillas", json={"tipo": tipo, "texto": "Acepto la teleconsulta y sus condiciones de uso."})
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()["id"]

    def test_cu37_firma_sello_revocacion_y_nueva_version(self):
        pid = self._plantilla()
        c = self.como("PACIENTE")
        self.assertEqual(c.post(f"{P}/consentimientos", json={"id_plantilla": pid, "firma_png": "x" * 30, "biometria_ok": False}).status_code, 422)
        r = c.post(f"{P}/consentimientos", json={"id_plantilla": pid, "firma_png": "x" * 30, "biometria_ok": True, "dispositivo": "Pixel"})
        self.assertEqual(r.status_code, 201, r.text)
        self.assertEqual(len(r.json()["sello_sha256"]), 64)
        self.assertEqual(c.post(f"{P}/consentimientos", json={"id_plantilla": pid, "firma_png": "x" * 30, "biometria_ok": True}).status_code, 409)
        # nueva versión -> el anterior queda REEMPLAZADO
        self._plantilla()
        estados = [x["estado"] for x in self.como("PACIENTE").get(f"{P}/consentimientos/mios").json()]
        self.assertIn("REEMPLAZADO", estados)
        self.assertEqual(self.como("PACIENTE").post(f"{P}/consentimientos/{r.json()['id']}/revocar", json={"motivo": "ya no"}).status_code, 409)

    # ---------------- CU38
    def test_cu38_sala_requiere_consentimiento_y_admision(self):
        c = self.como("PACIENTE")
        prueba = {"id_cita": 1, "camara_ok": True, "microfono_ok": True, "velocidad_mbps": 5, "latencia_ms": 50}
        # asegura un consentimiento vigente
        pid = self.como("ADMIN").get(f"{P}/consentimientos/plantilla-vigente").json()["id"] if \
            self.como("ADMIN").get(f"{P}/consentimientos/plantilla-vigente").status_code == 200 else self._plantilla()
        self.como("PACIENTE").post(f"{P}/consentimientos", json={"id_plantilla": pid, "firma_png": "y" * 30, "biometria_ok": True})
        mala = dict(prueba, camara_ok=False)
        self.assertEqual(self.como("PACIENTE").post(f"{P}/sala-espera/ingresar", json=mala).status_code, 422)
        r = self.como("PACIENTE").post(f"{P}/sala-espera/ingresar", json=prueba)
        self.assertEqual(r.status_code, 201, r.text)
        panel = self.como("MEDICO").get(f"{P}/sala-espera").json()
        self.assertEqual(panel[0]["paciente"], "Ana Rojas")
        a = self.como("MEDICO").post(f"{P}/sala-espera/{r.json()['id']}/admitir")
        self.assertEqual(a.json()["estado"], "ADMITIDO")
        self.assertEqual(self.como("PACIENTE").get(f"{P}/sala-espera").status_code, 403)

    # ---------------- CU39
    def test_cu39_tres_intentos_pasan_a_revision(self):
        rng = np.random.default_rng(1)
        a, b = rng.normal(size=128).tolist(), rng.normal(size=128).tolist()
        c = self.como("PACIENTE")
        for i in range(3):
            r = c.post(f"{P}/identidad/verificar", json={"vector_documento": a, "vector_selfie": b, "prueba_vida_ok": True})
        self.assertEqual(r.json()["estado"], "EN_REVISION")
        pend = self.como("RECEPCION").get(f"{P}/identidad/revision").json()
        r = self.como("RECEPCION").post(f"{P}/identidad/{pend[0]['id']}/aprobar")
        self.assertEqual(r.json()["estado"], "VERIFICADO")

    def test_cu39_deepface_verifica(self):
        from unittest import mock
        foto = "A" * 200
        c = self.como("PACIENTE")
        with mock.patch("app.modules.sprint5.router._comparar_deepface", return_value=(True, 0.71, "OpenCV SFace")):
            r = c.post(f"{P}/identidad/verificar-fotos", json={"foto_documento": foto, "selfie": foto, "prueba_vida_ok": True})
        self.assertEqual(r.json()["estado"], "VERIFICADO")
        self.assertEqual(r.json()["metodo"], "OpenCV SFace")
        with mock.patch("app.modules.sprint5.router._comparar_deepface", side_effect=ValueError("sin rostro")):
            r = self.como("PACIENTE").post(f"{P}/identidad/verificar-fotos",
                                          json={"foto_documento": foto, "selfie": foto, "prueba_vida_ok": True})
        self.assertIn(r.status_code, (409, 422))
        from app.modules.sprint5.models import VerificacionIdentidad
        with self.S() as s:  # deja al paciente sin verificar para las demás pruebas de CU39
            s.query(VerificacionIdentidad).delete()
            s.commit()

    def test_cu39_similitud(self):
        v = [1.0] * 32
        self.assertAlmostEqual(A.similitud_coseno(v, v), 1.0, places=5)

    # ---------------- CU40
    def test_cu40_rppg_recupera_72_lpm(self):
        fs, n = 30, 30 * 20
        t = np.arange(n) / fs
        pulso = 0.01 * np.sin(2 * math.pi * 1.2 * t)       # 72 lpm
        resp = 0.02 * np.sin(2 * math.pi * 0.25 * t)       # 15 rpm
        rgb = np.stack([100 + 0.3 * pulso + resp, 80 + pulso + resp, 70 + 0.5 * pulso + resp], axis=1)
        rgb += np.random.default_rng(0).normal(scale=0.001, size=rgb.shape)
        r = self.como("MEDICO").post(f"{P}/exploracion/rppg", json={"id_cita": 1, "fps": fs, "rgb": rgb.tolist()})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(abs(r.json()["lpm"] - 72) <= 3, r.json())
        self.assertTrue(r.json()["registrado"])

    # ---------------- CU41 / CU42
    def test_cu41_captura_y_cu42_movilidad(self):
        self.assertEqual(self.como("MEDICO").post(f"{P}/teleconsulta/1/capturas", json={"imagen_png": "z" * 40}).status_code, 201)
        self.assertEqual(self.como("PACIENTE").post(f"{P}/teleconsulta/1/capturas", json={"imagen_png": "z" * 40}).status_code, 403)
        r = self.como("PACIENTE").post(f"{P}/exploracion/movilidad", json={"articulacion": "HOMBRO", "angulos": [10, 40, 90, 120, 150, 160, 199]})
        self.assertEqual(r.status_code, 201, r.text)
        self.assertLess(r.json()["angulo_max"], 199)   # descarta el pico
        self.assertEqual(len(self.como("MEDICO").get(f"{P}/exploracion/movilidad/1").json()), 1)

    # ---------------- CU43
    def test_cu43_priorizacion_y_respuesta(self):
        c = self.como("PACIENTE")
        alta = c.post(f"{P}/consultas-asincronas", json={"descripcion": "Herida con pus, fiebre y sangrado", "fotos": ["a", "b"]}).json()
        baja = c.post(f"{P}/consultas-asincronas", json={"descripcion": "Control de una mancha leve", "fotos": []}).json()
        self.assertEqual(alta["prioridad"], "ALTA")
        self.assertEqual(baja["prioridad"], "BAJA")
        bandeja = self.como("MEDICO").get(f"{P}/consultas-asincronas").json()
        self.assertEqual(bandeja[0]["prioridad"], "ALTA")
        self.assertEqual(self.como("MEDICO").post(f"{P}/consultas-asincronas/{alta['id']}/responder", json={"respuesta": "Acuda hoy a urgencias"}).json()["estado"], "RESPONDIDA")

    # ---------------- CU44
    def test_cu44_tos_y_silencio(self):
        fs = 16000
        sil = (np.random.default_rng(0).normal(scale=0.001, size=fs * 2)).tolist()
        self.assertEqual(self.como("PACIENTE").post(f"{P}/analisis-tos", json={"fs": fs, "muestras": sil}).json()["clase"], "SIN_TOS")
        x = np.random.default_rng(1).normal(scale=0.001, size=fs * 2)
        for ini in (0.3, 1.1):
            i = int(ini * fs)
            x[i:i + 3000] += np.random.default_rng(2).normal(scale=0.6, size=3000)
        r = self.como("PACIENTE").post(f"{P}/analisis-tos", json={"fs": fs, "muestras": x.tolist()})
        self.assertEqual(r.status_code, 201, r.text)
        self.assertEqual(r.json()["episodios"], 2)

    # ---------------- CU45
    def test_cu45_toma_verificada_alerta_y_manual(self):
        c = self.como("PACIENTE")
        base = {"medicamento_esperado": "Paracetamol 500 mg"}
        self.assertEqual(c.post(f"{P}/tomas-medicamento", json={**base, "detectado": "paracetamol", "confianza": 0.9}).json()["tipo"], "VERIFICADA")
        self.assertEqual(c.post(f"{P}/tomas-medicamento", json={**base, "detectado": "ibuprofeno", "confianza": 0.9}).json()["tipo"], "ALERTA")
        self.assertEqual(c.post(f"{P}/tomas-medicamento", json={**base, "detectado": "x", "confianza": 0.2}).status_code, 422)
        self.assertEqual(c.post(f"{P}/tomas-medicamento", json={**base, "manual": True}).json()["tipo"], "MANUAL")

    # ---------------- CU46
    def test_cu46_riesgo_y_reasignacion(self):
        r = self.como("ADMIN").post(f"{P}/inasistencias/calcular").json()
        self.assertEqual(len(r), 2)
        riesgo = {x["id_cita"]: x["probabilidad"] for x in r}
        self.assertGreater(riesgo[1], riesgo[2])   # sin confirmar, temprano y con más anticipación
        self.assertEqual(self.como("ADMIN").post(f"{P}/inasistencias/2/reasignar").status_code, 409)
        self.assertEqual(self.como("ADMIN").post(f"{P}/inasistencias/1/recordatorio").json()["accion"], "RECORDATORIO")

    # ---------------- CU47
    def test_cu47_detecta_brote(self):
        lunes = A.lunes(date.today())
        with self.S() as s:
            for k in range(1, 9):
                for _ in range(2):
                    s.add(M.DiagnosticoSemanal(id_clinica=1, codigo_cie="A09", fecha=lunes - timedelta(weeks=k)))
            for _ in range(12):
                s.add(M.DiagnosticoSemanal(id_clinica=1, codigo_cie="A09", fecha=lunes))
            s.commit()
        r = self.como("ADMIN").post(f"{P}/epidemiologia/detectar").json()
        self.assertEqual(r["alertas_nuevas"][0]["codigo_cie"], "A09")
        al = self.como("ADMIN").get(f"{P}/epidemiologia/alertas").json()[0]
        self.assertEqual(self.como("ADMIN").post(f"{P}/epidemiologia/alertas/{al['id']}/atender").json()["estado"], "ATENDIDA")

    # ---------------- CU48
    def test_cu48_fhir_requiere_consentimiento_y_valida(self):
        self.assertEqual(self.como("MEDICO").get(f"{P}/fhir/exportar/1").status_code, 403)
        pid = self._plantilla("DATOS")
        self.como("PACIENTE").post(f"{P}/consentimientos", json={"id_plantilla": pid, "firma_png": "w" * 30, "biometria_ok": True})
        b = self.como("MEDICO").get(f"{P}/fhir/exportar/1")
        self.assertEqual(b.status_code, 200, b.text)
        self.assertEqual(b.json()["entry"][0]["resource"]["resourceType"], "Patient")
        self.assertEqual(self.como("MEDICO").get(f"{P}/fhir/exportar/2").status_code, 404)   # otro tenant
        self.assertEqual(self.como("MEDICO").post(f"{P}/fhir/importar", json={"institucion": "X", "bundle": {"resourceType": "Bundle"}}).status_code, 422)
        ok = self.como("MEDICO").post(f"{P}/fhir/importar", json={"institucion": "Hospital X", "bundle": b.json()})
        self.assertEqual(ok.json()["recursos"]["Patient"], 1)


if __name__ == "__main__":
    unittest.main()
