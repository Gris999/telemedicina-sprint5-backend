from pathlib import Path
"""Endpoints del Sprint 5: CU37 al CU48."""
import hashlib
import json
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Literal, Optional

import numpy as np
from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import func

from app.modules.appointments.models import Cita
from app.modules.medical_records.models import Paciente
from . import algoritmos as A
from .common import (ADMIN, MEDICO, PACIENTE, RECEPCION, Db, Tenant, UsuarioActual, auditar, exigir_rol,
                     paciente_de_entidad, paciente_del_usuario, rol)
from .models import (AlertaEpidemiologica, AnalisisTos, CapturaAnotada, Consentimiento, ConsultaAsincrona,
                     DiagnosticoSemanal, EntradaSalaEspera, IntercambioFhir, MedicionArticular,
                     PlantillaConsentimiento, RiesgoInasistencia, SignoVital, TomaMedicamento, VerificacionIdentidad)

router = APIRouter(tags=["Sprint 5 (CU37-CU48)"])


def _ahora():
    return datetime.now(timezone.utc)


def _cita_de_entidad(db, id_cita: int, tenant_id: int) -> Cita:
    c = db.query(Cita).filter(Cita.id_cita == id_cita, Cita.id_clinica == tenant_id).first()
    if c is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Cita no encontrada")
    return c


def _fila(o, *campos):
    return {c: getattr(o, c) for c in campos}


# ============================================================ CU37 Consentimientos
class PlantillaIn(BaseModel):
    tipo: Literal["TELECONSULTA", "DATOS"]
    texto: str = Field(min_length=20)


class FirmaIn(BaseModel):
    id_plantilla: int
    firma_png: str = Field(min_length=20, description="Trazo manuscrito en base64")
    biometria_ok: bool
    dispositivo: Optional[str] = None
    metodo: Optional[str] = Field(None, description="ROSTRO, HUELLA, PIN o CONTRASENA")
    password: Optional[str] = Field(None, description="Solo si el teléfono no tiene biometría ni bloqueo")


class RevocarIn(BaseModel):
    motivo: str = Field(min_length=3)


def sellar(texto: str, firma: str, id_paciente: int, fecha: datetime) -> str:
    return hashlib.sha256(f"{texto}|{firma}|{id_paciente}|{fecha.isoformat()}".encode()).hexdigest()


def consentimiento_vigente(db, id_paciente: int, tenant_id: int, tipo: str = "TELECONSULTA"):
    """Lo usa CU14 (y CU48) para bloquear el acceso sin consentimiento vigente."""
    return (db.query(Consentimiento).join(PlantillaConsentimiento)
            .filter(Consentimiento.id_paciente == id_paciente, Consentimiento.id_clinica == tenant_id,
                    Consentimiento.estado == "VIGENTE", PlantillaConsentimiento.tipo == tipo,
                    PlantillaConsentimiento.vigente.is_(True)).first())


@router.post("/consentimientos/plantillas", status_code=201)
def publicar_plantilla(datos: PlantillaIn, db: Db, user: UsuarioActual, tenant_id: Tenant):
    exigir_rol(user, ADMIN)
    previa = (db.query(PlantillaConsentimiento)
              .filter_by(id_clinica=tenant_id, tipo=datos.tipo, vigente=True).first())
    version = 1
    if previa:
        previa.vigente = False
        version = previa.version + 1
        for c in db.query(Consentimiento).filter_by(id_plantilla=previa.id, estado="VIGENTE"):
            c.estado = "REEMPLAZADO"
    p = PlantillaConsentimiento(id_clinica=tenant_id, tipo=datos.tipo, version=version, texto=datos.texto)
    db.add(p)
    db.flush()
    auditar(db, user, tenant_id, "plantillas_consentimiento", p.id, "CREAR", f"Versión {version} de {datos.tipo}")
    db.commit()
    return _fila(p, "id", "tipo", "version", "texto", "vigente")


@router.get("/consentimientos/plantilla-vigente")
def plantilla_vigente(db: Db, user: UsuarioActual, tenant_id: Tenant, tipo: str = "TELECONSULTA"):
    p = db.query(PlantillaConsentimiento).filter_by(id_clinica=tenant_id, tipo=tipo, vigente=True).first()
    if p is None:
        raise HTTPException(404, "No hay plantilla vigente")
    return _fila(p, "id", "tipo", "version", "texto")


@router.post("/consentimientos", status_code=201)
def firmar(datos: FirmaIn, db: Db, user: UsuarioActual, tenant_id: Tenant):
    exigir_rol(user, PACIENTE)
    if not datos.biometria_ok:
        # teléfonos sin huella, rostro ni bloqueo de pantalla: se confirma con la contraseña de la cuenta
        from app.core.security import verify_password
        if not datos.password or not verify_password(datos.password, user.password_hash):
            raise HTTPException(422, "Confirme su identidad: use la huella/rostro del teléfono o su contraseña")
    pac = paciente_del_usuario(db, user, tenant_id)
    pl = db.query(PlantillaConsentimiento).filter_by(id=datos.id_plantilla, id_clinica=tenant_id, vigente=True).first()
    if pl is None:
        raise HTTPException(409, "La plantilla no existe o ya no está vigente")
    previo = consentimiento_vigente(db, pac.id_paciente, tenant_id, pl.tipo)
    if previo:
        raise HTTPException(409, "Ya existe un consentimiento vigente de este tipo")
    ahora = _ahora()
    c = Consentimiento(id_clinica=tenant_id, id_paciente=pac.id_paciente, id_plantilla=pl.id, firma_png=datos.firma_png,
                       biometria_ok=datos.biometria_ok,
                       dispositivo=f"{datos.dispositivo or ''} ({datos.metodo or 'BIOMETRIA'})"[:100], firmado_en=ahora,
                       sello_sha256=sellar(pl.texto, datos.firma_png, pac.id_paciente, ahora))
    db.add(c)
    db.flush()
    auditar(db, user, tenant_id, "consentimientos", c.id, "FIRMA_CONSENTIMIENTO", f"Versión {pl.version}")
    db.commit()
    return {"id": c.id, "estado": c.estado, "sello_sha256": c.sello_sha256, "version": pl.version}


@router.get("/consentimientos/mios")
def mis_consentimientos(db: Db, user: UsuarioActual, tenant_id: Tenant):
    pac = paciente_del_usuario(db, user, tenant_id)
    filas = db.query(Consentimiento, PlantillaConsentimiento).join(PlantillaConsentimiento).filter(
        Consentimiento.id_paciente == pac.id_paciente, Consentimiento.id_clinica == tenant_id).all()
    return [{"id": c.id, "tipo": p.tipo, "version": p.version, "estado": c.estado, "firmado_en": c.firmado_en,
             "sello_sha256": c.sello_sha256} for c, p in filas]


@router.get("/consentimientos/paciente/{id_paciente}")
def consentimientos_paciente(id_paciente: int, db: Db, user: UsuarioActual, tenant_id: Tenant):
    exigir_rol(user, MEDICO, ADMIN, RECEPCION)
    paciente_de_entidad(db, id_paciente, tenant_id)
    filas = db.query(Consentimiento, PlantillaConsentimiento).join(PlantillaConsentimiento).filter(
        Consentimiento.id_paciente == id_paciente, Consentimiento.id_clinica == tenant_id).all()
    return [{"id": c.id, "tipo": p.tipo, "version": p.version, "estado": c.estado, "firmado_en": c.firmado_en}
            for c, p in filas]


@router.post("/consentimientos/{id}/revocar")
def revocar(id: int, datos: RevocarIn, db: Db, user: UsuarioActual, tenant_id: Tenant):
    exigir_rol(user, PACIENTE)
    pac = paciente_del_usuario(db, user, tenant_id)
    c = db.query(Consentimiento).filter_by(id=id, id_paciente=pac.id_paciente, id_clinica=tenant_id).first()
    if c is None or c.estado != "VIGENTE":
        raise HTTPException(409, "Solo se puede revocar un consentimiento vigente")
    c.estado, c.revocado_en, c.motivo_revocacion = "REVOCADO", _ahora(), datos.motivo
    auditar(db, user, tenant_id, "consentimientos", c.id, "REVOCAR_CONSENTIMIENTO", datos.motivo)
    db.commit()
    return {"id": c.id, "estado": c.estado}


# ============================================================ CU38 Sala de espera
class PruebaIn(BaseModel):
    id_cita: int
    camara_ok: bool
    microfono_ok: bool
    velocidad_mbps: float = Field(ge=0)
    latencia_ms: float = Field(ge=0)


def _evaluar_red(v: float, l: float) -> str:
    # l = ida y vuelta completa al API (TLS + servidor + BD), no un ping: ~300-900 ms es normal con buena conexión.
    if v >= 1.0 and l <= 1200:
        return "CORRECTO"
    return "ADVERTENCIA" if v >= 0.3 and l <= 3500 else "ERROR"


@router.post("/sala-espera/ingresar", status_code=201)
def ingresar_sala(datos: PruebaIn, db: Db, user: UsuarioActual, tenant_id: Tenant):
    exigir_rol(user, PACIENTE)
    pac = paciente_del_usuario(db, user, tenant_id)
    cita = _cita_de_entidad(db, datos.id_cita, tenant_id)
    if cita.id_paciente != pac.id_paciente:
        raise HTTPException(403, "La cita no pertenece al paciente")
    if not consentimiento_vigente(db, pac.id_paciente, tenant_id):
        raise HTTPException(403, "Debe firmar el consentimiento de teleconsulta (CU37)")
    red = _evaluar_red(datos.velocidad_mbps, datos.latencia_ms)
    resultado = {"camara": "CORRECTO" if datos.camara_ok else "ERROR",
                 "microfono": "CORRECTO" if datos.microfono_ok else "ERROR", "red": red}
    if "ERROR" in resultado.values():
        raise HTTPException(422, {"mensaje": "La prueba de dispositivos falló", "resultado": resultado})
    # Un paciente espera por una sola cita a la vez: se cierran sus entradas abiertas de otras citas.
    otras = (db.query(EntradaSalaEspera).join(Cita, Cita.id_cita == EntradaSalaEspera.id_cita)
             .filter(Cita.id_paciente == pac.id_paciente, EntradaSalaEspera.id_cita != cita.id_cita,
                     EntradaSalaEspera.estado == "EN_ESPERA").all())
    for o in otras:
        o.estado = "ABANDONO"
    e = db.query(EntradaSalaEspera).filter_by(id_cita=cita.id_cita, estado="EN_ESPERA").first()
    if e is None:
        e = EntradaSalaEspera(id_clinica=tenant_id, id_cita=cita.id_cita, resultado_prueba=resultado)
        db.add(e)
    else:
        e.resultado_prueba = resultado
    db.commit()
    return {"id": e.id, "estado": e.estado, "resultado": resultado}


@router.get("/sala-espera")
def panel_sala(db: Db, user: UsuarioActual, tenant_id: Tenant):
    exigir_rol(user, MEDICO)
    filas = (db.query(EntradaSalaEspera, Cita, Paciente).join(Cita, Cita.id_cita == EntradaSalaEspera.id_cita)
             .join(Paciente, Paciente.id_paciente == Cita.id_paciente)
             .filter(EntradaSalaEspera.id_clinica == tenant_id, EntradaSalaEspera.estado == "EN_ESPERA",
                     EntradaSalaEspera.ingreso_en >= _ahora() - timedelta(hours=12))
             .order_by(EntradaSalaEspera.ingreso_en).all())
    return [{"id": e.id, "id_cita": c.id_cita, "paciente": f"{p.nombres} {p.apellidos}", "hora": c.hora_inicio,
             "fecha": c.fecha_cita.isoformat() if c.fecha_cita else None, "estado": e.estado,
             "resultado": e.resultado_prueba, "ingreso_en": e.ingreso_en} for e, c, p in filas]


@router.post("/sala-espera/{id}/admitir")
def admitir(id: int, db: Db, user: UsuarioActual, tenant_id: Tenant):
    exigir_rol(user, MEDICO)
    e = db.query(EntradaSalaEspera).filter_by(id=id, id_clinica=tenant_id, estado="EN_ESPERA").first()
    if e is None:
        raise HTTPException(404, "El paciente ya no está en espera")
    e.estado, e.admitido_en = "ADMITIDO", _ahora()
    db.commit()
    return {"id": e.id, "estado": e.estado, "sala": f"teleconsulta-{e.id_cita}"}


@router.get("/sala-espera/{id}/estado")
def estado_sala(id: int, db: Db, user: UsuarioActual, tenant_id: Tenant):
    """El paciente consulta si el médico ya le admitió."""
    exigir_rol(user, PACIENTE)
    e = db.query(EntradaSalaEspera).filter_by(id=id, id_clinica=tenant_id).first()
    if e is None:
        raise HTTPException(404, "Entrada no encontrada")
    return {"id": e.id, "estado": e.estado, "sala": f"teleconsulta-{e.id_cita}", "id_cita": e.id_cita}


@router.post("/sala-espera/{id}/salir")
def salir_sala(id: int, db: Db, user: UsuarioActual, tenant_id: Tenant):
    exigir_rol(user, PACIENTE)
    e = db.query(EntradaSalaEspera).filter_by(id=id, id_clinica=tenant_id, estado="EN_ESPERA").first()
    if e is None:
        raise HTTPException(404, "Entrada no encontrada")
    e.estado = "ABANDONO"
    db.commit()
    return {"id": e.id, "estado": e.estado}


# ============================================================ CU39 Identidad
class IdentidadIn(BaseModel):
    vector_documento: List[float] = Field(min_length=16)
    vector_selfie: List[float] = Field(min_length=16)
    prueba_vida_ok: bool


@router.post("/identidad/verificar")
def verificar_identidad(datos: IdentidadIn, db: Db, user: UsuarioActual, tenant_id: Tenant):
    """Recibe solo los vectores faciales calculados en el teléfono; las imágenes no salen del dispositivo."""
    exigir_rol(user, PACIENTE)
    if not datos.prueba_vida_ok:
        raise HTTPException(422, "La prueba de vida no fue superada")
    pac = paciente_del_usuario(db, user, tenant_id)
    v = db.query(VerificacionIdentidad).filter_by(id_paciente=pac.id_paciente, id_clinica=tenant_id).first()
    if v is None:
        v = VerificacionIdentidad(id_clinica=tenant_id, id_paciente=pac.id_paciente, intentos=0)
        db.add(v)
    if v.estado == "VERIFICADO":
        raise HTTPException(409, "Su identidad ya está verificada")
    # EN_REVISION: el personal la revisará, pero el paciente puede volver a intentar mientras tanto
    try:
        sim = A.similitud_coseno(datos.vector_documento, datos.vector_selfie)
    except ValueError as e:
        raise HTTPException(422, str(e))
    v.intentos = (v.intentos or 0) + 1
    v.similitud = round(sim, 4)
    if sim >= A.UMBRAL_ROSTRO:
        v.estado = "VERIFICADO"
    elif v.intentos >= 3:
        v.estado = "EN_REVISION"
    else:
        v.estado = "SIN_VERIFICAR"
    v.actualizado_en = _ahora()
    db.flush()
    auditar(db, user, tenant_id, "verificaciones_identidad", v.id, "VERIFICAR_IDENTIDAD", v.estado)
    db.commit()
    return {"estado": v.estado, "similitud": v.similitud, "intentos": v.intentos}


class IdentidadFotosIn(BaseModel):
    foto_documento: str = Field(min_length=100, description="JPEG en base64 del anverso del carnet")
    selfie: str = Field(min_length=100, description="JPEG en base64 de la selfie")
    prueba_vida_ok: bool


def _imagen_bgr(b64: str):
    import base64
    import io
    import numpy as np
    from PIL import Image
    return np.asarray(Image.open(io.BytesIO(base64.b64decode(b64.split(",")[-1]))).convert("RGB"))[:, :, ::-1].copy()


def _comparar_sface(doc_b64: str, selfie_b64: str):
    """OpenCV YuNet (detección) + SFace (embedding): liviano, entra en el servidor gratis (~40 MB)."""
    import cv2
    m = Path(__file__).parent / "modelos"

    def rasgos(b64):
        im = _imagen_bgr(b64)
        esc = 640 / max(im.shape[:2])
        if esc < 1:
            im = cv2.resize(im, None, fx=esc, fy=esc)
        det = cv2.FaceDetectorYN.create(str(m / "rostro_yunet.onnx"), "", (im.shape[1], im.shape[0]), 0.8)
        _, caras = det.detect(im)
        if caras is None or len(caras) == 0:
            raise ValueError("sin rostro")
        cara = max(caras, key=lambda c: c[2] * c[3])
        rec = cv2.FaceRecognizerSF.create(str(m / "rostro_sface.onnx"), "")
        return rec, rec.feature(rec.alignCrop(im, cara))

    rec, a = rasgos(doc_b64)
    _, b = rasgos(selfie_b64)
    sim = float(rec.match(a, b, cv2.FaceRecognizerSF_FR_COSINE))
    return sim >= 0.363, round(sim, 4)  # umbral coseno publicado por OpenCV para SFace


def _comparar_facenet_onnx(doc_b64: str, selfie_b64: str):
    """Facenet de DeepFace (mismos pesos) exportado a ONNX: corre sin TensorFlow en el servidor gratis.
    Detección con YuNet; se compara con distancia coseno y el umbral de DeepFace para Facenet (0.40)."""
    import cv2
    import numpy as np
    import onnxruntime as ort
    m = Path(__file__).parent / "modelos"
    ses = ort.InferenceSession(str(m / "facenet.onnx"), providers=["CPUExecutionProvider"])

    def vector(b64):
        im = _imagen_bgr(b64)
        esc = 640 / max(im.shape[:2])
        if esc < 1:
            im = cv2.resize(im, None, fx=esc, fy=esc)
        det = cv2.FaceDetectorYN.create(str(m / "rostro_yunet.onnx"), "", (im.shape[1], im.shape[0]), 0.8)
        _, caras = det.detect(im)
        if caras is None or len(caras) == 0:
            raise ValueError("sin rostro")
        x, y, w, h = [int(round(v)) for v in max(caras, key=lambda c: c[2] * c[3])[:4]]
        cara = im[max(y, 0):y + h, max(x, 0):x + w][:, :, ::-1]  # RGB como DeepFace
        cara = cv2.resize(cara, (160, 160)).astype(np.float32)[None] / 255.0
        return ses.run(None, {"rostro": cara})[0][0]

    a, b = vector(doc_b64), vector(selfie_b64)
    dist = 1 - float(a @ b / (np.linalg.norm(a) * np.linalg.norm(b)))
    return dist <= 0.40, round(1 - dist, 4)


def _comparar_deepface(doc_b64: str, selfie_b64: str):
    """DeepFace (Facenet): servicio remoto (DEEPFACE_URL), o local si está instalado; si no, SFace de OpenCV."""
    import os
    url = os.getenv("DEEPFACE_URL", "").rstrip("/")
    if url:
        import httpx
        try:
            r = httpx.post(f"{url}/verificar", json={"foto_documento": doc_b64, "selfie": selfie_b64}, timeout=90)
            if r.status_code == 422:
                raise ValueError("sin rostro")
            r.raise_for_status()
            d = r.json()
            return bool(d["coincide"]), float(d["similitud"]), "DeepFace Facenet"
        except httpx.HTTPError:
            pass  # servicio dormido o caído: se usa SFace para no bloquear al paciente
    try:
        from deepface import DeepFace
    except ImportError:
        if (Path(__file__).parent / "modelos" / "facenet.onnx").exists():
            return (*_comparar_facenet_onnx(doc_b64, selfie_b64), "DeepFace Facenet (ONNX)")
        return (*_comparar_sface(doc_b64, selfie_b64), "OpenCV SFace")
    r = DeepFace.verify(_imagen_bgr(doc_b64), _imagen_bgr(selfie_b64), model_name="Facenet",
                        detector_backend="opencv", enforce_detection=True)
    # similitud = 1 - distancia coseno; DeepFace decide con su umbral validado para Facenet
    return bool(r["verified"]), round(1 - float(r["distance"]), 4), "DeepFace Facenet"


@router.post("/identidad/verificar-fotos")
def verificar_identidad_fotos(datos: IdentidadFotosIn, db: Db, user: UsuarioActual, tenant_id: Tenant):
    """CU39 con DeepFace: compara el rostro del carnet con la selfie (las fotos no se guardan)."""
    exigir_rol(user, PACIENTE)
    if not datos.prueba_vida_ok:
        raise HTTPException(422, "La prueba de vida no fue superada")
    pac = paciente_del_usuario(db, user, tenant_id)
    v = db.query(VerificacionIdentidad).filter_by(id_paciente=pac.id_paciente, id_clinica=tenant_id).first()
    if v is None:
        v = VerificacionIdentidad(id_clinica=tenant_id, id_paciente=pac.id_paciente, intentos=0)
        db.add(v)
    if v.estado == "VERIFICADO":
        raise HTTPException(409, "Su identidad ya está verificada")
    # EN_REVISION: el personal la revisará, pero el paciente puede volver a intentar mientras tanto
    try:
        coincide, sim, metodo = _comparar_deepface(datos.foto_documento, datos.selfie)
    except ValueError:
        raise HTTPException(422, "No se detectó un rostro claro en el carnet o en la selfie; repita las fotos")
    except ImportError:
        raise HTTPException(503, "El servicio de reconocimiento facial no está instalado en el servidor")
    v.intentos = (v.intentos or 0) + 1
    v.similitud = sim
    v.estado = "VERIFICADO" if coincide else ("EN_REVISION" if v.intentos >= 3 or v.estado == "EN_REVISION" else "SIN_VERIFICAR")
    v.actualizado_en = _ahora()
    db.flush()
    auditar(db, user, tenant_id, "verificaciones_identidad", v.id, "VERIFICAR_IDENTIDAD", f"{v.estado} ({metodo})")
    db.commit()
    return {"estado": v.estado, "similitud": v.similitud, "intentos": v.intentos, "metodo": metodo}


def _nombres_pacientes(db, ids) -> Dict[int, str]:
    ids = {i for i in ids if i}
    if not ids:
        return {}
    return {p.id_paciente: f"{p.nombres} {p.apellidos}" for p in db.query(Paciente).filter(Paciente.id_paciente.in_(ids))}


@router.get("/sprint5/pacientes")
def buscar_pacientes(db: Db, user: UsuarioActual, tenant_id: Tenant, q: str = ""):
    """Buscador de pacientes por nombre o CI para elegirlos en las pantallas del personal."""
    exigir_rol(user, MEDICO, ADMIN, RECEPCION)
    consulta = db.query(Paciente).filter(Paciente.id_clinica == tenant_id)
    if q.strip():
        t = f"%{q.strip()}%"
        consulta = consulta.filter((Paciente.nombres.ilike(t)) | (Paciente.apellidos.ilike(t)) | (Paciente.ci.ilike(t)))
    return [{"id_paciente": p.id_paciente, "nombre": f"{p.nombres} {p.apellidos}", "ci": p.ci}
            for p in consulta.order_by(Paciente.apellidos).limit(20)]


@router.get("/identidad/mia")
def mi_verificacion(db: Db, user: UsuarioActual, tenant_id: Tenant):
    exigir_rol(user, PACIENTE)
    pac = paciente_del_usuario(db, user, tenant_id)
    v = db.query(VerificacionIdentidad).filter_by(id_clinica=tenant_id, id_paciente=pac.id_paciente).first()
    if v is None:
        return {"estado": "SIN_VERIFICAR", "intentos": 0}
    return _fila(v, "id", "estado", "intentos", "similitud")


@router.get("/identidad/revision")
def pendientes_revision(db: Db, user: UsuarioActual, tenant_id: Tenant):
    exigir_rol(user, RECEPCION, ADMIN)
    filas = db.query(VerificacionIdentidad).filter_by(id_clinica=tenant_id, estado="EN_REVISION").all()
    nombres = _nombres_pacientes(db, [v.id_paciente for v in filas])
    return [{**_fila(v, "id", "id_paciente", "similitud", "intentos", "estado"), "paciente": nombres.get(v.id_paciente)}
            for v in filas]


@router.post("/identidad/{id}/{decision}")
def revisar(id: int, decision: Literal["aprobar", "rechazar"], db: Db, user: UsuarioActual, tenant_id: Tenant):
    exigir_rol(user, RECEPCION, ADMIN)
    v = db.query(VerificacionIdentidad).filter_by(id=id, id_clinica=tenant_id, estado="EN_REVISION").first()
    if v is None:
        raise HTTPException(404, "Verificación no encontrada")
    v.estado = "VERIFICADO" if decision == "aprobar" else "RECHAZADO"
    v.revisado_por = user.id_usuario
    auditar(db, user, tenant_id, "verificaciones_identidad", v.id, "REVISION_MANUAL", v.estado)
    db.commit()
    return {"id": v.id, "estado": v.estado}


# ============================================================ CU40 rPPG
class RppgIn(BaseModel):
    id_cita: int
    fps: float = Field(gt=5, le=120)
    rgb: List[List[float]] = Field(description="Promedio [R, G, B] de la piel por fotograma")


@router.post("/exploracion/rppg")
def medir_rppg(datos: RppgIn, db: Db, user: UsuarioActual, tenant_id: Tenant):
    exigir_rol(user, MEDICO)
    _cita_de_entidad(db, datos.id_cita, tenant_id)
    try:
        r = A.estimar_signos(datos.rgb, datos.fps)
    except ValueError as e:
        raise HTTPException(422, str(e))
    suficiente = r.confiable
    if suficiente:
        s = SignoVital(id_clinica=tenant_id, id_cita=datos.id_cita, frecuencia_cardiaca=r.lpm,
                       frecuencia_respiratoria=r.rpm, calidad=r.calidad)
        db.add(s)
        db.commit()
    return {"lpm": r.lpm, "rpm": r.rpm, "calidad": r.calidad, "consistencia": r.consistencia, "registrado": suficiente,
            "mensaje": None if suficiente else
            "La señal no fue clara (poca luz o movimiento). No se registró ningún valor: mejore la luz de frente, "
            "pida al paciente que se quede quieto y repita la medición."}


# ============================================================ CU41 Anotaciones
class CapturaIn(BaseModel):
    imagen_png: str = Field(min_length=20)
    nota: Optional[str] = None


@router.post("/teleconsulta/{id_cita}/capturas", status_code=201)
def guardar_captura(id_cita: int, datos: CapturaIn, db: Db, user: UsuarioActual, tenant_id: Tenant):
    exigir_rol(user, MEDICO)
    _cita_de_entidad(db, id_cita, tenant_id)
    c = CapturaAnotada(id_clinica=tenant_id, id_cita=id_cita, imagen_png=datos.imagen_png, nota=datos.nota)
    db.add(c)
    db.commit()
    return {"id": c.id}


@router.get("/teleconsulta/{id_cita}/capturas")
def listar_capturas(id_cita: int, db: Db, user: UsuarioActual, tenant_id: Tenant):
    exigir_rol(user, MEDICO)
    _cita_de_entidad(db, id_cita, tenant_id)
    return [_fila(c, "id", "nota", "creado_en") for c in db.query(CapturaAnotada).filter_by(id_cita=id_cita)]


# ============================================================ CU42 Movilidad
ARTICULACIONES = {"HOMBRO": 180, "CODO": 150, "RODILLA": 135, "CADERA": 120, "MUNECA": 80}


class MovilidadIn(BaseModel):
    articulacion: Literal["HOMBRO", "CODO", "RODILLA", "CADERA", "MUNECA"]
    angulos: List[float] = Field(min_length=5, description="Ángulo calculado por fotograma (grados)")


@router.post("/exploracion/movilidad", status_code=201)
def registrar_movilidad(datos: MovilidadIn, db: Db, user: UsuarioActual, tenant_id: Tenant):
    exigir_rol(user, PACIENTE)
    pac = paciente_del_usuario(db, user, tenant_id)
    validos = sorted(a for a in datos.angulos if 0 <= a <= 200)
    if len(validos) < 5:
        raise HTTPException(422, "No hay suficientes ángulos válidos")
    maximo = validos[int(len(validos) * 0.95) - 1]  # percentil 95: descarta picos de ruido
    m = MedicionArticular(id_clinica=tenant_id, id_paciente=pac.id_paciente, articulacion=datos.articulacion,
                          angulo_max=round(maximo, 1))
    db.add(m)
    db.commit()
    return {"id": m.id, "angulo_max": m.angulo_max, "rango_normal": ARTICULACIONES[datos.articulacion],
            "porcentaje": round(100 * m.angulo_max / ARTICULACIONES[datos.articulacion])}


@router.get("/exploracion/movilidad/{id_paciente}")
def evolucion_movilidad(id_paciente: int, db: Db, user: UsuarioActual, tenant_id: Tenant,
                        articulacion: Optional[str] = None):
    if rol(user) in PACIENTE:
        id_paciente = paciente_del_usuario(db, user, tenant_id).id_paciente
    else:
        exigir_rol(user, MEDICO)
        paciente_de_entidad(db, id_paciente, tenant_id)
    q = db.query(MedicionArticular).filter_by(id_paciente=id_paciente, id_clinica=tenant_id)
    if articulacion:
        q = q.filter_by(articulacion=articulacion)
    return [_fila(m, "articulacion", "angulo_max", "medido_en") for m in q.order_by(MedicionArticular.medido_en)]


# ============================================================ CU43 Consulta asíncrona
class AsincronaIn(BaseModel):
    descripcion: str = Field(min_length=10)
    fotos: List[str] = Field(default_factory=list, max_length=5)


class RespuestaIn(BaseModel):
    respuesta: str = Field(min_length=5)


ORDEN = {"ALTA": 0, "MEDIA": 1, "BAJA": 2}


@router.post("/consultas-asincronas", status_code=201)
def crear_asincrona(datos: AsincronaIn, db: Db, user: UsuarioActual, tenant_id: Tenant):
    exigir_rol(user, PACIENTE)
    pac = paciente_del_usuario(db, user, tenant_id)
    nitidas = A.fotos_nitidas(datos.fotos)
    # una foto borrosa no se analiza: la IA no "baja" la prioridad por una imagen que no puede ver bien
    prob_imagen = A.probabilidad_lesion(nitidas) if nitidas else None
    prioridad, puntaje, horas = A.priorizar(datos.descripcion, len(datos.fotos), prob_imagen)
    c = ConsultaAsincrona(id_clinica=tenant_id, id_paciente=pac.id_paciente, descripcion=datos.descripcion,
                          fotos=datos.fotos, prioridad=prioridad, puntaje_ia=puntaje,
                          plazo=_ahora() + timedelta(hours=horas))
    db.add(c)
    db.commit()
    return {"id": c.id, "prioridad": prioridad, "puntaje_ia": puntaje, "plazo_horas": horas,
            "probabilidad_lesion": prob_imagen, "fotos_borrosas": len(datos.fotos) - len(nitidas),
            "aviso": "Alguna foto salió borrosa y no fue analizada por la IA; el médico igual la verá." if len(nitidas) < len(datos.fotos) else None}


@router.get("/consultas-asincronas")
def bandeja(db: Db, user: UsuarioActual, tenant_id: Tenant):
    if rol(user) in PACIENTE:
        pac = paciente_del_usuario(db, user, tenant_id)
        q = db.query(ConsultaAsincrona).filter_by(id_clinica=tenant_id, id_paciente=pac.id_paciente)
    else:
        exigir_rol(user, MEDICO)
        q = db.query(ConsultaAsincrona).filter(ConsultaAsincrona.id_clinica == tenant_id,
                                               ConsultaAsincrona.estado != "RESPONDIDA")
    ahora = _ahora()
    salida = []
    q = q.all()
    nombres = _nombres_pacientes(db, [c.id_paciente for c in q])
    for c in q:
        plazo = c.plazo if c.plazo.tzinfo else c.plazo.replace(tzinfo=timezone.utc)
        salida.append({**_fila(c, "id", "descripcion", "prioridad", "puntaje_ia", "estado", "respuesta", "fotos", "id_paciente"),
                       "paciente": nombres.get(c.id_paciente), "creado_en": getattr(c, "creado_en", None),
                       "plazo": plazo, "vencida": c.estado != "RESPONDIDA" and plazo < ahora})
    return sorted(salida, key=lambda x: (not x["vencida"], ORDEN[x["prioridad"]], x["plazo"]))


@router.post("/consultas-asincronas/{id}/responder")
def responder(id: int, datos: RespuestaIn, db: Db, user: UsuarioActual, tenant_id: Tenant):
    exigir_rol(user, MEDICO)
    c = db.query(ConsultaAsincrona).filter_by(id=id, id_clinica=tenant_id).first()
    if c is None or c.estado == "RESPONDIDA":
        raise HTTPException(409, "La consulta no existe o ya fue respondida")
    c.estado, c.respuesta, c.id_medico = "RESPONDIDA", datos.respuesta, user.id_usuario
    auditar(db, user, tenant_id, "consultas_asincronas", c.id, "RESPONDER", "Consulta asíncrona respondida")
    db.commit()
    return {"id": c.id, "estado": c.estado}


# ============================================================ CU44 Tos
class TosIn(BaseModel):
    fs: int = Field(ge=8000, le=48000)
    muestras: List[float] = Field(min_length=4000)


@router.post("/analisis-tos", status_code=201)
def analizar_tos(datos: TosIn, db: Db, user: UsuarioActual, tenant_id: Tenant):
    exigir_rol(user, PACIENTE)
    pac = paciente_del_usuario(db, user, tenant_id)
    try:
        car = A.caracteristicas_audio(datos.muestras, datos.fs)
    except ValueError as e:
        raise HTTPException(422, str(e))
    clase, conf = A.clasificar_tos(car)
    metodo = "reglas"
    modelo = A.modelo_tos()
    v2 = A.modelos_tos_v2() if clase != "SIN_TOS" else None
    salud = None
    if v2 is not None:
        r = A.predecir_tos_v2(A.vector_tos_v2(datos.muestras, datos.fs), v2)
        (clase, conf), salud = r["tipo"], r["salud"]
        metodo = "COUGHVID v2 (ONNX, calibrado)"
    elif clase != "SIN_TOS" and modelo is not None:
        # Doble control: la red (COUGHVID) y la regla acústica deben coincidir, la red debe estar segura
        # y el audio debe parecerse a los del entrenamiento; si no, el resultado es NO_CONCLUYENTE.
        v = A.vector_tos(datos.muestras, datos.fs)
        z = abs((v - np.asarray(modelo["media"])) / np.asarray(modelo["escala"])).max()
        clase_ia, p_ia = A.predecir_tos(v, modelo)
        metodo = "MLP COUGHVID + reglas"
        if clase_ia == clase and p_ia >= 0.75 and z <= 4:
            # confianza calibrada: nunca mayor que la exactitud medida de ambos acuerdos
            conf = round(min(0.85, (p_ia + conf) / 2), 3)
        else:
            clase, conf = "NO_CONCLUYENTE", round(max(p_ia, conf), 3)
    car["metodo"] = metodo
    if salud is not None:
        car["salud"], car["confianza_salud"] = salud
    if clase == "SIN_TOS":
        return {"clase": clase, "mensaje": "No se escuchó ninguna tos. Acerque el teléfono a la boca (20–30 cm), tosa fuerte 2 o 3 veces y evite ruidos de fondo."}
    a = AnalisisTos(id_clinica=tenant_id, id_paciente=pac.id_paciente, clase=clase, confianza=conf,
                    episodios=car["episodios"], caracteristicas=car)
    db.add(a)
    db.commit()
    return {"id": a.id, "clase": clase, "confianza": conf, "episodios": car["episodios"], "metodo": metodo,
            "salud": car.get("salud"), "confianza_salud": car.get("confianza_salud"),
            "aviso": "Resultado orientativo: no reemplaza la evaluación médica"}


@router.get("/analisis-tos/mios")
def mis_analisis_tos(db: Db, user: UsuarioActual, tenant_id: Tenant):
    pac = paciente_del_usuario(db, user, tenant_id)
    filas = db.query(AnalisisTos).filter_by(id_paciente=pac.id_paciente, id_clinica=tenant_id)
    return [{**_fila(a, "id", "clase", "confianza", "episodios", "creado_en"), "salud": (a.caracteristicas or {}).get("salud")}
            for a in sorted(filas, key=lambda a: a.creado_en, reverse=True)]


@router.get("/analisis-tos/{id_paciente}")
def historial_tos(id_paciente: int, db: Db, user: UsuarioActual, tenant_id: Tenant):
    exigir_rol(user, MEDICO)
    paciente_de_entidad(db, id_paciente, tenant_id)
    return [{**_fila(a, "id", "clase", "confianza", "episodios", "creado_en"), "salud": (a.caracteristicas or {}).get("salud")}
            for a in db.query(AnalisisTos).filter_by(id_paciente=id_paciente, id_clinica=tenant_id)]


# ============================================================ CU45 Toma de medicamentos
class TomaIn(BaseModel):
    medicamento_esperado: str
    id_tratamiento: Optional[int] = None
    detectado: Optional[str] = Field(None, description="Etiqueta del detector en el teléfono")
    confianza: Optional[float] = Field(None, ge=0, le=1)
    manual: bool = False


def _normalizar(t: str) -> str:
    import unicodedata
    t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode().lower().replace("_", " ")
    return t.split()[0] if t.split() else ""


@router.post("/tomas-medicamento", status_code=201)
def registrar_toma(datos: TomaIn, db: Db, user: UsuarioActual, tenant_id: Tenant):
    exigir_rol(user, PACIENTE)
    pac = paciente_del_usuario(db, user, tenant_id)
    if datos.manual:
        tipo = "MANUAL"
    elif not datos.detectado or (datos.confianza or 0) < ((A.modelo_pastillas() or (None, {}))[1].get("umbral", 0.6)):
        raise HTTPException(422, "Medicamento no reconocido: acerque la pastilla o registre la toma manualmente")
    else:
        tipo = "VERIFICADA" if _normalizar(datos.detectado) == _normalizar(datos.medicamento_esperado) else "ALERTA"
    t = TomaMedicamento(id_clinica=tenant_id, id_paciente=pac.id_paciente, id_tratamiento=datos.id_tratamiento,
                        medicamento_esperado=datos.medicamento_esperado, medicamento_detectado=datos.detectado,
                        confianza=datos.confianza, tipo=tipo)
    db.add(t)
    id_dosis = _marcar_dosis(db, tenant_id, datos) if tipo in ("VERIFICADA", "MANUAL") else None
    db.commit()
    return {"id": t.id, "tipo": tipo, "id_dosis": id_dosis, "detectado": datos.detectado, "confianza": datos.confianza,
            "mensaje": "El medicamento no coincide con su tratamiento" if tipo == "ALERTA" else "Toma registrada"}


def _marcar_dosis(db, tenant_id: int, datos: TomaIn) -> Optional[int]:
    """CU17: marca como INGERIDA la dosis pendiente más cercana a la hora actual de ese medicamento."""
    from app.modules.medical_records.tratamientos.models import TratamientoDosis, TratamientoMedicamento
    if datos.id_tratamiento is None:
        return None
    ahora = _ahora()
    meds = db.query(TratamientoMedicamento).filter_by(id_clinica=tenant_id, id_tratamiento=datos.id_tratamiento,
                                                      estado="ACTIVO").all()
    clave = _normalizar(datos.medicamento_esperado)
    ids = [m.id_medicamento_plan for m in meds if _normalizar(m.medicamento_nombre) == clave]
    if not ids:
        return None
    pendientes = db.query(TratamientoDosis).filter(
        TratamientoDosis.id_clinica == tenant_id, TratamientoDosis.id_medicamento_plan.in_(ids),
        TratamientoDosis.estado.in_(["PENDIENTE", "POSPUESTA"]), TratamientoDosis.cancelada_en_utc.is_(None),
        TratamientoDosis.programada_en_utc <= ahora + timedelta(hours=2)).all()
    if not pendientes:
        return None
    def _dist(d):
        p = d.programada_en_utc if d.programada_en_utc.tzinfo else d.programada_en_utc.replace(tzinfo=timezone.utc)
        return abs((p - ahora).total_seconds())
    dosis = min(pendientes, key=_dist)
    dosis.estado, dosis.efectiva_en_utc, dosis.registrada_en_utc = "INGERIDA", ahora, ahora
    dosis.nota = f"Verificada con cámara (CU45): {datos.detectado or 'registro manual'}"
    return dosis.id_dosis


class TomaFotoIn(BaseModel):
    medicamento_esperado: str
    id_tratamiento: Optional[int] = None
    foto: str = Field(min_length=100, description="JPEG en base64 de la pastilla")


@router.post("/tomas-medicamento/foto", status_code=201)
def registrar_toma_foto(datos: TomaFotoIn, db: Db, user: UsuarioActual, tenant_id: Tenant):
    """CU45 con YOLO: el servidor reconoce la pastilla en la foto y registra la toma."""
    exigir_rol(user, PACIENTE)
    try:
        r = A.reconocer_pastilla(datos.foto)
    except Exception:  # noqa: BLE001
        raise HTTPException(422, "La imagen no es válida")
    if r is None:
        raise HTTPException(503, "El modelo de reconocimiento de pastillas aún no fue entrenado")
    detectado, confianza = r
    return registrar_toma(TomaIn(medicamento_esperado=datos.medicamento_esperado, id_tratamiento=datos.id_tratamiento,
                                 detectado=detectado, confianza=confianza), db, user, tenant_id)


# ============================================================ CU46 Inasistencias
def _factores(db, cita: Cita, hoy: date) -> Dict[str, float]:
    """Variables del modelo. Solo cuentan las inasistencias registradas (NO_ASISTIO/AUSENTE): una cita pasada que
    quedó "confirmada" no prueba que el paciente faltó (el sistema no cierra todas las citas)."""
    anteriores = db.query(Cita).filter(Cita.id_paciente == cita.id_paciente, Cita.id_cita != cita.id_cita,
                                       Cita.fecha_cita < (cita.fecha_cita or hoy),
                                       Cita.estado != "CANCELADA").all()
    previas = min(10, sum(1 for c in anteriores if (c.estado or "").strip() in ("NO_ASISTIO", "AUSENTE")))
    creada = cita.fecha_creacion.date() if cita.fecha_creacion else hoy
    pac = db.query(Paciente).filter_by(id_paciente=cita.id_paciente).first()
    edad = ((hoy - pac.fecha_nacimiento).days / 365.25) if pac and pac.fecha_nacimiento else 40.0
    dia = (cita.fecha_cita or hoy).weekday()
    r = db.query(RiesgoInasistencia).filter_by(id_cita=cita.id_cita).first()
    return {"inasistencias_previas": float(previas), "citas_previas": float(min(30, len(anteriores))),
            "dias_anticipacion": float(max(0, ((cita.fecha_cita or hoy) - creada).days)),
            "primera_vez": 1.0 if not anteriores else 0.0, "edad": round(edad, 1),
            "recordatorio": 1.0 if r is not None and r.accion == "RECORDATORIO" else 0.0,
            "lunes": 1.0 if dia == 0 else 0.0, "sabado": 1.0 if dia == 5 else 0.0}


@router.post("/inasistencias/calcular")
def calcular_riesgos(db: Db, user: UsuarioActual, tenant_id: Tenant, fecha: Optional[date] = None):
    exigir_rol(user, ADMIN, RECEPCION)
    hoy = date.today()
    fecha = fecha or hoy + timedelta(days=1)
    citas = db.query(Cita).filter(Cita.id_clinica == tenant_id, Cita.fecha_cita == fecha,
                                  Cita.estado.notin_(["CANCELADA", "ATENDIDA"])).all()
    salida = []
    for c in citas:
        f = _factores(db, c, hoy)
        p, nivel = A.riesgo_inasistencia(f)
        r = db.query(RiesgoInasistencia).filter_by(id_cita=c.id_cita).first() or RiesgoInasistencia(
            id_clinica=tenant_id, id_cita=c.id_cita)
        r.probabilidad, r.nivel, r.factores, r.calculado_en = p, nivel, f, _ahora()
        db.add(r)
        salida.append({"id_cita": c.id_cita, "probabilidad": p, "nivel": nivel, "factores": f})
    db.commit()
    return sorted(salida, key=lambda x: -x["probabilidad"])


@router.get("/inasistencias")
def panel_riesgo(db: Db, user: UsuarioActual, tenant_id: Tenant, nivel: Optional[str] = None):
    exigir_rol(user, ADMIN, RECEPCION)
    q = db.query(RiesgoInasistencia).filter_by(id_clinica=tenant_id)
    if nivel:
        q = q.filter_by(nivel=nivel)
    filas = q.order_by(RiesgoInasistencia.probabilidad.desc()).all()
    citas = {c.id_cita: c for c in db.query(Cita).filter(Cita.id_cita.in_([r.id_cita for r in filas] or [0]))}
    nombres = _nombres_pacientes(db, [c.id_paciente for c in citas.values()])
    salida = []
    for r in filas:
        c = citas.get(r.id_cita)
        salida.append({**_fila(r, "id_cita", "probabilidad", "nivel", "factores", "accion"),
                       "paciente": nombres.get(c.id_paciente) if c else None,
                       "fecha": c.fecha_cita if c else None, "hora": c.hora_inicio if c else None,
                       "modalidad": c.modalidad if c else None})
    return salida


@router.post("/inasistencias/{id_cita}/{accion}")
def actuar_riesgo(id_cita: int, accion: Literal["recordatorio", "reasignar"], db: Db, user: UsuarioActual,
                  tenant_id: Tenant):
    exigir_rol(user, ADMIN, RECEPCION)
    r = db.query(RiesgoInasistencia).filter_by(id_cita=id_cita, id_clinica=tenant_id).first()
    if r is None:
        raise HTTPException(404, "Primero calcule el riesgo de la cita")
    cita = _cita_de_entidad(db, id_cita, tenant_id)
    reasignado = None
    if accion == "reasignar":
        if cita.estado == "CONFIRMADA":
            raise HTTPException(409, "La cita ya fue confirmada por el paciente")
        cita.estado = "CANCELADA"
        r.accion = "REASIGNADA"
    else:
        r.accion = "RECORDATORIO"
    auditar(db, user, tenant_id, "riesgos_inasistencia", r.id, accion.upper(), f"Cita {id_cita}")
    db.commit()
    if accion == "reasignar":
        # CU07: el cupo liberado se ofrece al siguiente paciente de la lista de espera
        from app.modules.appointments.lista_espera.service import reasignar_por_cancelacion
        from app.modules.communications.notificaciones.hooks import notificar_cita_actualizada
        try:
            res = reasignar_por_cancelacion(db, cita)
            reasignado = getattr(res, "id_inscripcion", None) if res is not None else None
        except Exception:  # noqa: BLE001 - la cancelación ya quedó registrada
            db.rollback()
        notificar_cita_actualizada(db, cita, "CANCELADA", False)
    notificado = None
    if accion == "recordatorio":
        try:
            notificado = _recordatorio_reforzado(db, cita)
        except Exception:  # noqa: BLE001 - la acción queda registrada aunque el envío falle
            db.rollback()
            notificado = False
    return {"id_cita": id_cita, "accion": r.accion, "inscripcion_reasignada": reasignado, "notificado": notificado}


def _recordatorio_reforzado(db, cita: Cita) -> bool:
    """CU20: recordatorio adicional por todos los canales pidiendo confirmar la cita."""
    from app.modules.communications.notificaciones.service import NotificacionService
    pac = db.get(Paciente, cita.id_paciente)
    if pac is None or not getattr(pac, "id_usuario", None):
        return False
    srv = NotificacionService(db)
    srv.emitir_notificacion(
        id_usuario=int(pac.id_usuario), id_clinica=cita.id_clinica, tipo="RECORDATORIO_CITA",
        titulo="Confirme su cita", mensaje=f"Tiene una consulta el {cita.fecha_cita} a las {cita.hora_inicio}. "
        "Por favor confírmela; si no puede asistir, cancélela para liberar el turno.",
        canal_objetivo="MULTI", canal_badge="Push", recurso_tipo="CITA", recurso_id=str(cita.id_cita),
        idempotency_key=f"riesgo-recordatorio-{cita.id_cita}-{date.today()}")
    try:
        srv.procesar_outbox(limite=5)
    except Exception:  # noqa: BLE001
        pass
    db.commit()
    return True


# ============================================================ CU47 Epidemiología
def _diagnosticos_hce(db, tenant_id: int, desde: date, hasta: date):
    """Diagnósticos reales registrados en la historia clínica: consultas, fichas y teleconsultas."""
    from sqlalchemy import text
    sql = text("""
        SELECT d.codigo_cie, CAST(c.fecha_consulta AS DATE) FROM diagnosticos d JOIN consultas c ON c.id_consulta = d.id_consulta
         WHERE c.id_clinica = :t AND c.fecha_consulta >= :a AND c.fecha_consulta < :b
        UNION ALL
        SELECT codigo_cie10, fecha_atencion FROM fichas_clinicas
         WHERE id_clinica = :t AND codigo_cie10 IS NOT NULL AND fecha_atencion >= :a AND fecha_atencion < :b
        UNION ALL
        SELECT diagnostico_cie10, CAST(fecha_inicio AS DATE) FROM sesiones_teleconsulta
         WHERE id_clinica = :t AND diagnostico_cie10 IS NOT NULL AND fecha_inicio >= :a AND fecha_inicio < :b""")
    try:
        with db.begin_nested():
            return [(r[0], r[1] if isinstance(r[1], date) else date.fromisoformat(str(r[1])[:10]))
                    for r in db.execute(sql, {"t": tenant_id, "a": desde, "b": hasta})]
    except Exception:
        return []


@router.post("/epidemiologia/detectar")
def detectar_brotes(db: Db, user: UsuarioActual, tenant_id: Tenant, semana: Optional[date] = None,
                    semanas_historial: int = Query(8, ge=3, le=52)):
    exigir_rol(user, ADMIN)
    inicio = A.lunes(semana or date.today())
    desde = inicio - timedelta(weeks=semanas_historial)
    filas = db.query(DiagnosticoSemanal).filter(DiagnosticoSemanal.id_clinica == tenant_id,
                                                DiagnosticoSemanal.fecha >= desde,
                                                DiagnosticoSemanal.fecha < inicio + timedelta(days=7)).all()
    casos_hce = [(d.codigo_cie, d.fecha) for d in filas] + _diagnosticos_hce(db, tenant_id, desde, inicio + timedelta(days=7))
    por_codigo: Dict[str, Counter] = {}
    for cie, fecha in casos_hce:
        if not cie or not fecha:
            continue
        # se agrupa por categoría CIE-10 de 3 caracteres (J06.9 y J06.0 cuentan como J06)
        por_codigo.setdefault(cie.strip().upper()[:3], Counter())[A.lunes(fecha)] += 1
    nuevas = []
    for cie, conteo in por_codigo.items():
        historial = [conteo.get(inicio - timedelta(weeks=k), 0) for k in range(1, semanas_historial + 1)]
        umbral = A.umbral_semanal(historial)
        casos = conteo.get(inicio, 0)
        if casos > umbral:
            a = db.query(AlertaEpidemiologica).filter_by(id_clinica=tenant_id, codigo_cie=cie, semana=inicio).first()
            if a is None:
                a = AlertaEpidemiologica(id_clinica=tenant_id, codigo_cie=cie, semana=inicio, casos=casos,
                                         umbral=round(umbral, 2))
                db.add(a)
                nuevas.append({"codigo_cie": cie, "casos": casos, "umbral": round(umbral, 2)})
    db.commit()
    return {"semana": inicio, "alertas_nuevas": nuevas}


@router.get("/epidemiologia/alertas")
def alertas(db: Db, user: UsuarioActual, tenant_id: Tenant, estado: Optional[str] = None):
    exigir_rol(user, ADMIN, MEDICO)
    q = db.query(AlertaEpidemiologica).filter_by(id_clinica=tenant_id)
    if estado:
        q = q.filter_by(estado=estado)
    return [{**_fila(a, "id", "codigo_cie", "semana", "casos", "umbral", "estado"),
             "enfermedad": A.NOMBRES_CIE.get((a.codigo_cie or "")[:3], a.codigo_cie)}
            for a in q.order_by(AlertaEpidemiologica.semana.desc())]


@router.post("/epidemiologia/alertas/{id}/atender")
def atender_alerta(id: int, db: Db, user: UsuarioActual, tenant_id: Tenant):
    exigir_rol(user, ADMIN)
    a = db.query(AlertaEpidemiologica).filter_by(id=id, id_clinica=tenant_id, estado="ACTIVA").first()
    if a is None:
        raise HTTPException(404, "Alerta activa no encontrada")
    a.estado = "ATENDIDA"
    auditar(db, user, tenant_id, "alertas_epidemiologicas", a.id, "ATENDER", a.codigo_cie)
    db.commit()
    return {"id": a.id, "estado": a.estado}


# ============================================================ CU48 HL7 FHIR R4
def _uuid(tipo: str, ident) -> str:
    import uuid
    return f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, f'telemedicina-sprint5/{tipo}/{ident}')}"


def _sin_vacios(x):
    """FHIR no admite null ni listas/objetos vacíos."""
    if isinstance(x, dict):
        d = {k: _sin_vacios(v) for k, v in x.items()}
        return {k: v for k, v in d.items() if v not in (None, "", [], {})}
    if isinstance(x, list):
        return [v for v in (_sin_vacios(i) for i in x) if v not in (None, "", [], {})]
    return x


def bundle_paciente(p: Paciente, signos: List[SignoVital]) -> dict:
    genero = {"M": "male", "F": "female", "MASCULINO": "male", "FEMENINO": "female"}.get((p.genero or "").upper(), "unknown")
    ref_pac = _uuid("Patient", p.id_paciente)
    entradas = [{"fullUrl": ref_pac, "resource": {
        "resourceType": "Patient", "id": str(p.id_paciente),
        "identifier": [{"system": "urn:bo:ci", "value": f"{p.ci or ''}{p.complemento or ''}"}],
        "name": [{"family": p.apellidos, "given": [p.nombres]}], "gender": genero,
        "birthDate": p.fecha_nacimiento.isoformat() if p.fecha_nacimiento else None,
        "telecom": [{"system": "phone", "value": p.telefono}] if p.telefono else None}}]
    categoria = [{"coding": [{"system": "http://terminology.hl7.org/CodeSystem/observation-category",
                              "code": "vital-signs", "display": "Vital Signs"}]}]
    for s in signos:
        fecha = getattr(s, "creado_en", None) or getattr(s, "fecha", None) or getattr(s, "created_at", None)
        for campo, loinc, nombre in (("frecuencia_cardiaca", "8867-4", "Heart rate"),
                                     ("frecuencia_respiratoria", "9279-1", "Respiratory rate")):
            valor = getattr(s, campo, None)
            if not valor:
                continue
            entradas.append({"fullUrl": _uuid(f"Observation-{campo}", s.id), "resource": {
                "resourceType": "Observation", "id": f"{campo.replace('_', '-')}-{s.id}", "status": "final",
                "category": categoria,
                "code": {"coding": [{"system": "http://loinc.org", "code": loinc, "display": nombre}], "text": nombre},
                "subject": {"reference": ref_pac},
                "effectiveDateTime": fecha.isoformat() if fecha else None,
                "valueQuantity": {"value": valor, "unit": "/min",
                                  "system": "http://unitsofmeasure.org", "code": "/min"}}})
    return _sin_vacios({"resourceType": "Bundle", "type": "collection", "entry": entradas})


def validar_bundle(b: dict) -> List[str]:
    errores = []
    if b.get("resourceType") != "Bundle":
        errores.append("resourceType debe ser Bundle")
    if b.get("type") not in {"collection", "document", "transaction", "batch", "searchset"}:
        errores.append("type de Bundle inválido")
    for i, e in enumerate(b.get("entry") or []):
        r = e.get("resource") or {}
        if "resourceType" not in r:
            errores.append(f"entry[{i}] sin resourceType")
        if r.get("resourceType") == "Patient" and not r.get("name"):
            errores.append(f"entry[{i}] Patient sin name")
        if r.get("resourceType") == "Observation" and not (r.get("code") and r.get("status")):
            errores.append(f"entry[{i}] Observation sin code o status")
    if not b.get("entry"):
        errores.append("El Bundle no tiene recursos")
    return errores


@router.get("/fhir/exportar/{id_paciente}")
def exportar_fhir(id_paciente: int, db: Db, user: UsuarioActual, tenant_id: Tenant):
    exigir_rol(user, MEDICO, ADMIN)
    p = paciente_de_entidad(db, id_paciente, tenant_id)
    if not consentimiento_vigente(db, id_paciente, tenant_id, "DATOS"):
        raise HTTPException(403, "El paciente no tiene consentimiento vigente para compartir datos (CU37)")
    signos = (db.query(SignoVital).join(Cita, Cita.id_cita == SignoVital.id_cita)
              .filter(Cita.id_paciente == id_paciente, SignoVital.id_clinica == tenant_id).all())
    b = bundle_paciente(p, signos)
    errores = validar_bundle(b)
    if errores:
        raise HTTPException(422, {"errores": errores})
    reg = IntercambioFhir(id_clinica=tenant_id, id_paciente=id_paciente, direccion="EXPORTAR",
                          recursos=len(b["entry"]))
    db.add(reg)
    db.flush()
    auditar(db, user, tenant_id, "intercambios_fhir", reg.id, "EXPORTAR_FHIR", f"{len(b['entry'])} recursos")
    db.commit()
    return b


HAPI_BASE = "https://hapi.fhir.org/baseR4"


@router.post("/fhir/validar-hapi/{id_paciente}")
def validar_en_hapi(id_paciente: int, db: Db, user: UsuarioActual, tenant_id: Tenant):
    """CU48: valida el Bundle del paciente contra el servidor público de pruebas HAPI FHIR ($validate).

    Solo para datos de prueba: el servidor HAPI es público.
    """
    import httpx
    exigir_rol(user, MEDICO, ADMIN)
    p = paciente_de_entidad(db, id_paciente, tenant_id)
    if not consentimiento_vigente(db, id_paciente, tenant_id, "DATOS"):
        raise HTTPException(403, "El paciente no tiene consentimiento vigente para compartir datos (CU37)")
    signos = (db.query(SignoVital).join(Cita, Cita.id_cita == SignoVital.id_cita)
              .filter(Cita.id_paciente == id_paciente, SignoVital.id_clinica == tenant_id).all())
    b = bundle_paciente(p, signos)
    try:
        r = httpx.post(f"{HAPI_BASE}/Bundle/$validate", json=b, timeout=30,
                       headers={"Content-Type": "application/fhir+json", "Accept": "application/fhir+json"})
    except httpx.HTTPError as e:
        raise HTTPException(502, f"No se pudo contactar al servidor HAPI: {e}")
    oo = r.json() if r.headers.get("content-type", "").find("json") >= 0 else {}
    problemas = [{"severidad": i.get("severity"), "detalle": i.get("diagnostics")}
                 for i in oo.get("issue", []) if i.get("severity") in ("error", "fatal")]
    return {"servidor": HAPI_BASE, "http": r.status_code, "valido": r.status_code == 200 and not problemas,
            "errores": problemas, "recursos": len(b["entry"])}


class ImportarIn(BaseModel):
    institucion: str
    bundle: dict


@router.post("/fhir/importar")
def importar_fhir(datos: ImportarIn, db: Db, user: UsuarioActual, tenant_id: Tenant):
    exigir_rol(user, MEDICO, ADMIN)
    errores = validar_bundle(datos.bundle)
    if errores:
        raise HTTPException(422, {"errores": errores})
    tipos = Counter(e["resource"]["resourceType"] for e in datos.bundle["entry"])
    reg = IntercambioFhir(id_clinica=tenant_id, direccion="IMPORTAR", institucion=datos.institucion,
                          recursos=sum(tipos.values()))
    db.add(reg)
    db.flush()
    auditar(db, user, tenant_id, "intercambios_fhir", reg.id, "IMPORTAR_FHIR", json.dumps(dict(tipos)))
    db.commit()
    return {"id": reg.id, "recursos": dict(tipos)}
