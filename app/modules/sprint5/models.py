"""Tablas nuevas del Sprint 5 (CU37 al CU48). Todas llevan id_clinica (multitenant)."""
from sqlalchemy import (Boolean, Column, Date, DateTime, Float, ForeignKey, Integer, BigInteger,
                        String, Text, UniqueConstraint, JSON, func)

from app.core.database import Base

ID = BigInteger().with_variant(Integer, "sqlite")


def _id():
    return Column(ID, primary_key=True, autoincrement=True)


def _clinica():
    return Column(ID, ForeignKey("clinicas.id_clinica"), nullable=False, index=True)


def _paciente():
    return Column(ID, ForeignKey("pacientes.id_paciente"), nullable=False, index=True)


def _cita(nullable=False):
    return Column(ID, ForeignKey("citas.id_cita"), nullable=nullable, index=True)


def _ahora():
    return Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


# ---------- CU37 Consentimientos informados
class PlantillaConsentimiento(Base):
    __tablename__ = "plantillas_consentimiento"
    id = _id()
    id_clinica = _clinica()
    tipo = Column(String(30), nullable=False)          # TELECONSULTA | DATOS
    version = Column(Integer, nullable=False)
    texto = Column(Text, nullable=False)
    vigente = Column(Boolean, nullable=False, default=True)
    creado_en = _ahora()
    __table_args__ = (UniqueConstraint("id_clinica", "tipo", "version", name="uq_plantilla_version"),)


class Consentimiento(Base):
    __tablename__ = "consentimientos"
    id = _id()
    id_clinica = _clinica()
    id_paciente = _paciente()
    id_plantilla = Column(ID, ForeignKey("plantillas_consentimiento.id"), nullable=False)
    estado = Column(String(20), nullable=False, default="VIGENTE")   # VIGENTE | REVOCADO | REEMPLAZADO
    firma_png = Column(Text, nullable=False)          # imagen base64 del trazo
    sello_sha256 = Column(String(64), nullable=False)
    dispositivo = Column(String(120), nullable=True)
    biometria_ok = Column(Boolean, nullable=False)
    firmado_en = _ahora()
    revocado_en = Column(DateTime(timezone=True), nullable=True)
    motivo_revocacion = Column(Text, nullable=True)


# ---------- CU38 Sala de espera
class EntradaSalaEspera(Base):
    __tablename__ = "sala_espera"
    id = _id()
    id_clinica = _clinica()
    id_cita = _cita()
    resultado_prueba = Column(JSON, nullable=False)
    estado = Column(String(20), nullable=False, default="EN_ESPERA")  # EN_ESPERA | ADMITIDO | ABANDONO
    ingreso_en = _ahora()
    admitido_en = Column(DateTime(timezone=True), nullable=True)


# ---------- CU39 Verificación de identidad
class VerificacionIdentidad(Base):
    __tablename__ = "verificaciones_identidad"
    id = _id()
    id_clinica = _clinica()
    id_paciente = _paciente()
    similitud = Column(Float, nullable=True)
    intentos = Column(Integer, nullable=False, default=0)
    estado = Column(String(20), nullable=False, default="SIN_VERIFICAR")  # VERIFICADO | EN_REVISION | RECHAZADO
    revisado_por = Column(ID, nullable=True)
    actualizado_en = _ahora()


# ---------- CU40 Signos vitales por cámara
class SignoVital(Base):
    __tablename__ = "signos_vitales_rppg"
    id = _id()
    id_clinica = _clinica()
    id_cita = _cita()
    frecuencia_cardiaca = Column(Integer, nullable=True)
    frecuencia_respiratoria = Column(Integer, nullable=True)
    calidad = Column(Float, nullable=False)
    medido_en = _ahora()


# ---------- CU41 Anotaciones
class CapturaAnotada(Base):
    __tablename__ = "capturas_anotadas"
    id = _id()
    id_clinica = _clinica()
    id_cita = _cita()
    imagen_png = Column(Text, nullable=False)
    nota = Column(Text, nullable=True)
    creado_en = _ahora()


# ---------- CU42 Movilidad articular
class MedicionArticular(Base):
    __tablename__ = "mediciones_articulares"
    id = _id()
    id_clinica = _clinica()
    id_paciente = _paciente()
    articulacion = Column(String(30), nullable=False)
    angulo_max = Column(Float, nullable=False)
    medido_en = _ahora()


# ---------- CU43 Consulta asíncrona
class ConsultaAsincrona(Base):
    __tablename__ = "consultas_asincronas"
    id = _id()
    id_clinica = _clinica()
    id_paciente = _paciente()
    descripcion = Column(Text, nullable=False)
    fotos = Column(JSON, nullable=False, default=list)
    prioridad = Column(String(10), nullable=False)       # ALTA | MEDIA | BAJA
    puntaje_ia = Column(Float, nullable=False)
    plazo = Column(DateTime(timezone=True), nullable=False)
    estado = Column(String(20), nullable=False, default="PRIORIZADA")  # PRIORIZADA | EN_REVISION | RESPONDIDA
    respuesta = Column(Text, nullable=True)
    id_medico = Column(ID, nullable=True)
    creado_en = _ahora()


# ---------- CU44 Análisis de tos
class AnalisisTos(Base):
    __tablename__ = "analisis_tos"
    id = _id()
    id_clinica = _clinica()
    id_paciente = _paciente()
    clase = Column(String(20), nullable=False)          # SECA | PRODUCTIVA | SIN_TOS
    confianza = Column(Float, nullable=False)
    episodios = Column(Integer, nullable=False)
    caracteristicas = Column(JSON, nullable=False)
    creado_en = _ahora()


# ---------- CU45 Verificación de toma de medicamentos
class TomaMedicamento(Base):
    __tablename__ = "tomas_medicamento"
    id = _id()
    id_clinica = _clinica()
    id_paciente = _paciente()
    id_tratamiento = Column(ID, nullable=True)
    medicamento_esperado = Column(String(200), nullable=False)
    medicamento_detectado = Column(String(200), nullable=True)
    confianza = Column(Float, nullable=True)
    tipo = Column(String(20), nullable=False)          # VERIFICADA | ALERTA | MANUAL
    tomada_en = _ahora()


# ---------- CU46 Riesgo de inasistencia
class RiesgoInasistencia(Base):
    __tablename__ = "riesgos_inasistencia"
    id = _id()
    id_clinica = _clinica()
    id_cita = _cita()
    probabilidad = Column(Float, nullable=False)
    nivel = Column(String(10), nullable=False)
    factores = Column(JSON, nullable=False)
    accion = Column(String(30), nullable=True)          # RECORDATORIO | REASIGNADA
    calculado_en = _ahora()
    __table_args__ = (UniqueConstraint("id_cita", name="uq_riesgo_cita"),)


# ---------- CU47 Vigilancia epidemiológica
class AlertaEpidemiologica(Base):
    __tablename__ = "alertas_epidemiologicas"
    id = _id()
    id_clinica = _clinica()
    codigo_cie = Column(String(10), nullable=False)
    semana = Column(Date, nullable=False)
    casos = Column(Integer, nullable=False)
    umbral = Column(Float, nullable=False)
    estado = Column(String(20), nullable=False, default="ACTIVA")  # ACTIVA | ATENDIDA
    __table_args__ = (UniqueConstraint("id_clinica", "codigo_cie", "semana", name="uq_alerta_semana"),)


class DiagnosticoSemanal(Base):
    """Casos diagnosticados por código CIE (lo alimenta la HCE)."""
    __tablename__ = "diagnosticos_semanales"
    id = _id()
    id_clinica = _clinica()
    codigo_cie = Column(String(10), nullable=False, index=True)
    fecha = Column(Date, nullable=False, index=True)


# ---------- CU48 Intercambio HL7 FHIR
class IntercambioFhir(Base):
    __tablename__ = "intercambios_fhir"
    id = _id()
    id_clinica = _clinica()
    id_paciente = Column(ID, nullable=True)
    direccion = Column(String(10), nullable=False)       # EXPORTAR | IMPORTAR
    institucion = Column(String(200), nullable=True)
    recursos = Column(Integer, nullable=False)
    creado_en = _ahora()
