"""Dependencias y utilidades compartidas por los CU37-CU48."""
from typing import Annotated, Iterable

from fastapi import Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.audit import registrar_auditoria
from app.core.database import get_db
from app.modules.auth.dependencies import get_current_user, get_required_tenant_id
from app.modules.auth.models import Usuario
from app.modules.medical_records.models import Paciente

Db = Annotated[Session, Depends(get_db)]
Tenant = Annotated[int, Depends(get_required_tenant_id)]
UsuarioActual = Annotated[Usuario, Depends(get_current_user)]

PACIENTE = {"PACIENTE"}
MEDICO = {"MEDICO", "MÉDICO"}
ADMIN = {"ADMIN", "ADMINISTRADOR"}
RECEPCION = {"RECEPCION", "RECEPCIÓN"}


def rol(user: Usuario) -> str:
    return str(user.rol or "").strip().upper()


def exigir_rol(user: Usuario, *grupos: Iterable[str]) -> None:
    permitidos = set().union(*grupos)
    if rol(user) not in permitidos:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Permiso denegado para este rol")


def paciente_del_usuario(db: Session, user: Usuario, tenant_id: int) -> Paciente:
    p = (db.query(Paciente)
         .filter(Paciente.id_usuario == user.id_usuario, Paciente.id_clinica == tenant_id)
         .first())
    if p is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "El usuario no tiene perfil de paciente en esta entidad")
    return p


def paciente_de_entidad(db: Session, id_paciente: int, tenant_id: int) -> Paciente:
    p = db.query(Paciente).filter(Paciente.id_paciente == id_paciente, Paciente.id_clinica == tenant_id).first()
    if p is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Paciente no encontrado")
    return p


def auditar(db: Session, user: Usuario, tenant_id: int, tabla: str, registro_id: int, accion: str, descripcion: str):
    registrar_auditoria(db, id_usuario=user.id_usuario, id_clinica=tenant_id, tabla_afectada=tabla,
                        registro_id=registro_id, accion=accion, descripcion=descripcion)
