"""Sprint 5 (CU37-CU48): tablas de consentimientos, sala de espera, identidad,
signos rPPG, capturas, movilidad, consultas asíncronas, tos, tomas, riesgo de
inasistencia, vigilancia epidemiológica e intercambios FHIR."""
from alembic import op

revision = "sprint5_cu37_cu48_033"
down_revision = "merge_heads_cu20_cu29_032"
branch_labels = None
depends_on = None

TABLAS = ["plantillas_consentimiento", "consentimientos", "sala_espera", "verificaciones_identidad",
          "signos_vitales_rppg", "capturas_anotadas", "mediciones_articulares", "consultas_asincronas",
          "analisis_tos", "tomas_medicamento", "riesgos_inasistencia", "alertas_epidemiologicas",
          "diagnosticos_semanales", "intercambios_fhir"]


def upgrade():
    from app.core.database import Base
    import app.modules.sprint5.models  # noqa: F401
    bind = op.get_bind()
    Base.metadata.create_all(bind, tables=[Base.metadata.tables[t] for t in TABLAS])


def downgrade():
    for t in reversed(TABLAS):
        op.drop_table(t)
