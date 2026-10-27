from contextlib import contextmanager
from datetime import date, datetime, time, timedelta, timezone
from functools import wraps
import hmac
import os
from pathlib import Path
import secrets
import sqlite3

import click
from flask import (
    Flask, abort, flash, g, redirect, render_template, request, session, url_for,
)
from sqlalchemy import event, func, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError, OperationalError

from models import db, Reserva, Turma, Usuario


def agora():
    return datetime.now(timezone(timedelta(hours=-3))).replace(tzinfo=None)


@event.listens_for(Engine, "connect")
def configurar_sqlite(conexao, _):
    if isinstance(conexao, sqlite3.Connection):
        cursor = conexao.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


class RegraNegocio(Exception):
    pass


@contextmanager
def transacao_escrita():
    db.session.rollback()
    try:
        db.session.execute(text("BEGIN IMMEDIATE"))
        yield
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise


def acesso(perfil):
    def decorar(view):
        @wraps(view)
        def verificar(*args, **kwargs):
            if g.usuario is None:
                flash("Faça login para continuar.", "warning")
                return redirect(url_for("login"))
            if g.usuario.perfil != perfil:
                abort(403)
            return view(*args, **kwargs)
        return verificar
    return decorar


def create_app(test_config=None):
    app = Flask(__name__)
    app.config.from_mapping(
        SQLALCHEMY_DATABASE_URI="sqlite:///academia.db",
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        SQLALCHEMY_ENGINE_OPTIONS={"connect_args": {"timeout": 10}},
        PERMANENT_SESSION_LIFETIME=timedelta(minutes=30),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE") == "1",
        MAX_CONTENT_LENGTH=64 * 1024,
    )
    if test_config:
        app.config.update(test_config)

    Path(app.instance_path).mkdir(parents=True, exist_ok=True)
    if not app.config.get("SECRET_KEY"):
        app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY")
    if not app.config.get("SECRET_KEY"):
        chave = Path(app.instance_path) / "secret_key"
        try:
            with chave.open("x", encoding="utf-8") as arquivo:
                arquivo.write(secrets.token_hex(32))
        except FileExistsError:
            pass
        app.config["SECRET_KEY"] = chave.read_text(encoding="utf-8").strip()

    db.init_app(app)

    @app.before_request
    def carregar_sessao():
        g.usuario = None
        usuario_id = session.get("usuario_id")
        if usuario_id:
            instante = datetime.now(timezone.utc).timestamp()
            ultima = session.get("ultima_atividade", 0)
            limite = app.permanent_session_lifetime.total_seconds()
            if instante - ultima >= limite:
                session.clear()
                flash("Sessão expirada por inatividade. Faça login novamente.", "warning")
            else:
                g.usuario = db.session.get(Usuario, usuario_id)
                if g.usuario is None:
                    session.clear()
                else:
                    session["ultima_atividade"] = instante

        publica = request.endpoint == "login"
        if request.method == "POST" and (g.usuario is not None or publica):
            esperado = session.get("csrf_token", "")
            recebido = request.form.get("csrf_token", "")
            if not esperado or not hmac.compare_digest(esperado.encode(), recebido.encode()):
                abort(400, description="Formulário expirado. Recarregue a página e tente novamente.")

    @app.context_processor
    def contexto():
        def csrf_token():
            if "csrf_token" not in session:
                session["csrf_token"] = secrets.token_urlsafe(32)
            return session["csrf_token"]
        return {"csrf_token": csrf_token, "usuario_atual": g.usuario}

    @app.get("/")
    def index():
        hoje = agora().date()
        segunda = hoje - timedelta(days=hoje.weekday())
        try:
            semana = date.fromisoformat(request.args.get("semana", segunda.isoformat()))
        except ValueError:
            abort(400, description="Data de semana inválida.")
        semana -= timedelta(days=semana.weekday())
        inicio = datetime.combine(semana, time.min)
        fim = inicio + timedelta(days=7)
        turmas = db.session.scalars(
            select(Turma).where(Turma.inicio >= inicio, Turma.inicio < fim)
            .order_by(Turma.inicio, Turma.modalidade)
        ).all()
        ocupacao = dict(db.session.execute(
            select(Reserva.turma_id, func.count(Reserva.id))
            .where(Reserva.ativa.is_(True)).group_by(Reserva.turma_id)
        ).all())
        minhas = {}
        if g.usuario and g.usuario.perfil == "aluno":
            minhas = {r.turma_id: r.id for r in db.session.scalars(
                select(Reserva).where(
                    Reserva.usuario_id == g.usuario.id, Reserva.ativa.is_(True)
                )
            )}
        return render_template(
            "index.html", turmas=turmas, ocupacao=ocupacao, minhas=minhas,
            semana=semana, anterior=semana-timedelta(days=7),
            proxima=semana+timedelta(days=7), fim_semana=(fim-timedelta(days=1)).date(),
            agora=agora(),
        )

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if g.usuario:
            return redirect(url_for("aluno" if g.usuario.perfil == "aluno" else "recepcao"))
        if request.method == "POST":
            email = request.form.get("email", "").strip().lower()
            senha = request.form.get("senha", "")
            usuario = db.session.scalar(select(Usuario).where(Usuario.email == email))
            if usuario and usuario.verificar_senha(senha):
                session.clear()
                session.permanent = True
                session["usuario_id"] = usuario.id
                session["ultima_atividade"] = datetime.now(timezone.utc).timestamp()
                flash("Login realizado com sucesso.", "success")
                return redirect(url_for("aluno" if usuario.perfil == "aluno" else "recepcao"))
            flash("E-mail ou senha inválidos.", "danger")
            return render_template("login.html"), 401
        return render_template("login.html")

    @app.post("/logout")
    def logout():
        session.clear()
        flash("Você saiu da sua conta.", "info")
        return redirect(url_for("index"))

    @app.get("/aluno")
    @acesso("aluno")
    def aluno():
        reservas = db.session.scalars(
            select(Reserva).join(Turma).where(
                Reserva.usuario_id == g.usuario.id, Reserva.ativa.is_(True),
                Turma.inicio > agora(),
            ).order_by(Turma.inicio)
        ).all()
        return render_template("aluno.html", reservas=reservas)

    @app.post("/reservar/<int:turma_id>")
    @acesso("aluno")
    def reservar(turma_id):
        usuario_id = g.usuario.id
        try:
            with transacao_escrita():
                usuario = db.session.get(Usuario, usuario_id)
                turma = db.get_or_404(Turma, turma_id)
                reserva = db.session.scalar(select(Reserva).where(
                    Reserva.usuario_id == usuario_id, Reserva.turma_id == turma_id
                ))
                if reserva and reserva.ativa:
                    raise RegraNegocio("Você já tem uma reserva nesta turma.")
                if turma.inicio <= agora():
                    raise RegraNegocio("Esta aula já começou. Escolha outro horário.")
                if usuario.mensalidade != "em_dia":
                    raise RegraNegocio("Mensalidade pendente. Procure a recepção para regularizar.")
                ocupadas = db.session.scalar(select(func.count(Reserva.id)).where(
                    Reserva.turma_id == turma_id, Reserva.ativa.is_(True)
                ))
                if ocupadas >= turma.capacidade:
                    raise RegraNegocio("Turma cheia. Não há vagas disponíveis.")
                if reserva:
                    reserva.ativa = True
                    reserva.criada_em = agora()
                else:
                    db.session.add(Reserva(
                        usuario_id=usuario_id, turma_id=turma_id, criada_em=agora()
                    ))
            flash("Reserva confirmada! Confira suas próximas aulas.", "success")
        except RegraNegocio as erro:
            flash(str(erro), "warning")
        except IntegrityError:
            flash("Reserva já registrada. Confira suas próximas aulas.", "info")
        except OperationalError:
            flash("Banco ocupado no momento. Tente novamente em alguns segundos.", "warning")
        return redirect(url_for("aluno"))

    @app.post("/cancelar/<int:reserva_id>")
    @acesso("aluno")
    def cancelar(reserva_id):
        usuario_id = g.usuario.id
        try:
            with transacao_escrita():
                reserva = db.get_or_404(Reserva, reserva_id)
                if reserva.usuario_id != usuario_id:
                    abort(403)
                if not reserva.ativa:
                    raise RegraNegocio("Esta reserva já foi cancelada.")
                if reserva.turma.inicio <= agora():
                    raise RegraNegocio("Esta aula já começou e não pode mais ser cancelada.")
                reserva.ativa = False
            flash("Reserva cancelada. A vaga foi liberada.", "success")
        except RegraNegocio as erro:
            flash(str(erro), "warning")
        except OperationalError:
            flash("Banco ocupado no momento. Tente novamente em alguns segundos.", "warning")
        return redirect(url_for("aluno"))

    @app.get("/admin")
    @app.get("/recepcao")
    @acesso("recepcao")
    def recepcao():
        try:
            dia = date.fromisoformat(request.args.get("dia", agora().date().isoformat()))
        except ValueError:
            abort(400, description="Data inválida.")
        inicio = datetime.combine(dia, time.min)
        turmas = db.session.scalars(select(Turma).where(
            Turma.inicio >= inicio, Turma.inicio < inicio+timedelta(days=1)
        ).order_by(Turma.inicio)).all()
        alunos = db.session.scalars(select(Usuario).where(
            Usuario.perfil == "aluno"
        ).order_by(Usuario.nome)).all()
        listas = {t.id: db.session.scalars(select(Usuario).join(Reserva).where(
            Reserva.turma_id == t.id, Reserva.ativa.is_(True)
        ).order_by(Usuario.nome)).all() for t in turmas}
        return render_template("recepcao.html", turmas=turmas, alunos=alunos,
                               listas=listas, dia=dia)

    @app.post("/recepcao/mensalidade/<int:usuario_id>")
    @acesso("recepcao")
    def mensalidade(usuario_id):
        status = request.form.get("mensalidade")
        if status not in {"em_dia", "pendente"}:
            abort(400, description="Situação de mensalidade inválida.")
        try:
            with transacao_escrita():
                usuario = db.get_or_404(Usuario, usuario_id)
                if usuario.perfil != "aluno":
                    abort(400, description="Selecione um aluno.")
                usuario.mensalidade = status
            flash("Situação da mensalidade atualizada.", "success")
        except OperationalError:
            flash("Banco ocupado no momento. Tente novamente em alguns segundos.", "warning")
        return redirect(url_for("recepcao"))

    @app.cli.command("init-db")
    def init_db():
        db.create_all()
        click.echo("Banco inicializado em instance/academia.db.")

    return app


if __name__ == "__main__":
    app = create_app()
    with app.app_context():
        db.create_all()
    app.run(host="127.0.0.1", port=5000, debug=False)
