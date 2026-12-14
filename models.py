from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import check_password_hash, generate_password_hash

db = SQLAlchemy()


class Usuario(db.Model):
    __tablename__ = "usuarios"
    __table_args__ = (
        db.CheckConstraint("perfil IN ('aluno', 'recepcao')", name="ck_perfil"),
        db.CheckConstraint(
            "mensalidade IN ('em_dia', 'pendente')", name="ck_mensalidade"
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    nome = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(254), unique=True, nullable=False)
    senha_hash = db.Column(db.String(256), nullable=False)
    perfil = db.Column(db.String(20), nullable=False, default="aluno")
    mensalidade = db.Column(db.String(20), nullable=False, default="pendente")
    telefone = db.Column(db.String(30), nullable=True)
    matricula_funcional = db.Column(db.String(40), unique=True, nullable=True)
    termos_aceitos_em = db.Column(db.DateTime, nullable=True)
    reservas = db.relationship(
        "Reserva",
        back_populates="usuario",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    def definir_senha(self, senha):
        self.senha_hash = generate_password_hash(senha)

    def verificar_senha(self, senha):
        return check_password_hash(self.senha_hash, senha)


class Turma(db.Model):
    __tablename__ = "turmas"
    __table_args__ = (
        db.CheckConstraint("capacidade > 0", name="ck_capacidade"),
        db.CheckConstraint("fim > inicio", name="ck_horarios"),
        db.UniqueConstraint("modalidade", "inicio", name="uq_modalidade_inicio"),
    )

    id = db.Column(db.Integer, primary_key=True)
    modalidade = db.Column(db.String(80), nullable=False)
    professor = db.Column(db.String(120), nullable=False)
    inicio = db.Column(db.DateTime, nullable=False, index=True)
    fim = db.Column(db.DateTime, nullable=False)
    capacidade = db.Column(db.Integer, nullable=False)
    reservas = db.relationship(
        "Reserva",
        back_populates="turma",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    def total_ativas(self, instante):
        return 0 if self.fim <= instante else self.total_confirmadas()

    def total_confirmadas(self):
        return db.session.scalar(db.select(db.func.count(Reserva.id)).where(
            Reserva.turma_id == self.id, Reserva.confirmada.is_(True)
        ))


class Reserva(db.Model):
    __tablename__ = "reservas"
    __table_args__ = (
        db.UniqueConstraint("usuario_id", "turma_id", name="uq_aluno_turma"),
        db.Index("ix_reserva_turma_ativa", "turma_id", "ativa"),
    )

    id = db.Column(db.Integer, primary_key=True)
    usuario_id = db.Column(
        db.Integer, db.ForeignKey("usuarios.id", ondelete="CASCADE"), nullable=False
    )
    turma_id = db.Column(
        db.Integer, db.ForeignKey("turmas.id", ondelete="CASCADE"), nullable=False
    )
    criada_em = db.Column(db.DateTime, nullable=False)
    confirmada = db.Column("ativa", db.Boolean, nullable=False, default=True)
    usuario = db.relationship("Usuario", back_populates="reservas")
    turma = db.relationship("Turma", back_populates="reservas")

    def situacao(self, instante):
        if not self.confirmada:
            return "cancelada"
        if self.turma.fim <= instante:
            return "concluída"
        return "ativa"
