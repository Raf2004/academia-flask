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


def normalizar_email(valor):
    email = (valor or "").strip().lower()
    if not email or len(email) > 254 or "@" not in email or "." not in email.split("@", 1)[1]:
        return None
    return email


def validar_dados_usuario(form, incluir_telefone=True, senha_campo=None, confirmar_senha=False):
    nome = form.get("nome", "").strip()
    email_raw = form.get("email", "").strip()
    telefone = form.get("telefone", "").strip() if incluir_telefone else ""
    dados = {"nome": nome, "email": email_raw}
    if incluir_telefone:
        dados["telefone"] = telefone

    email = normalizar_email(email_raw)
    if not nome or len(nome) > 120:
        return None, dados, "Informe seu nome completo (até 120 caracteres)."
    if not email:
        return None, dados, "Informe um e-mail válido."
    if incluir_telefone and len(telefone) > 30:
        return None, dados, "Telefone deve ter no máximo 30 caracteres."

    limpos = {"nome": nome, "email": email, "telefone": telefone or None}
    if senha_campo is not None:
        senha = form.get(senha_campo, "")
        obrigatoria = senha_campo == "senha"
        if (obrigatoria or senha) and len(senha) < 8:
            msg = "A senha deve ter pelo menos 8 caracteres." if obrigatoria else "A nova senha deve ter pelo menos 8 caracteres."
            return None, dados, msg
        if confirmar_senha and senha != form.get("confirmar_senha", ""):
            return None, dados, "A confirmação de senha não confere."
        limpos["senha"] = senha

    return limpos, dados, None


def iniciar_sessao(usuario):
    session.clear()
    session.permanent = True
    session["usuario_id"] = usuario.id
    session["ultima_atividade"] = datetime.now(timezone.utc).timestamp()


def parsear_formulario_turma(form):
    modalidade = form.get("modalidade", "").strip()
    professor = form.get("professor", "").strip()
    data_str = form.get("data", "").strip()
    hora_inicio_str = form.get("hora_inicio", "").strip()
    hora_fim_str = form.get("hora_fim", "").strip()
    cap_str = form.get("capacidade", "").strip()
    bruto = {
        "modalidade": modalidade, "professor": professor, "data": data_str,
        "hora_inicio": hora_inicio_str, "hora_fim": hora_fim_str, "capacidade": cap_str,
    }
    if not modalidade or len(modalidade) > 80:
        return None, bruto, "Informe a modalidade (até 80 caracteres)."
    if not professor or len(professor) > 120:
        return None, bruto, "Informe o nome do professor (até 120 caracteres)."
    try:
        dia = date.fromisoformat(data_str)
        h_ini = time.fromisoformat(hora_inicio_str)
        h_fim = time.fromisoformat(hora_fim_str)
    except ValueError:
        return None, bruto, "Informe data e horários válidos."
    inicio = datetime.combine(dia, h_ini)
    fim = datetime.combine(dia, h_fim)
    if fim <= inicio:
        return None, bruto, "O horário de término deve ser posterior ao início."
    try:
        capacidade = int(cap_str)
    except ValueError:
        return None, bruto, "Informe uma capacidade numérica válida."
    if capacidade < 1 or capacidade > 500:
        return None, bruto, "A capacidade deve ser entre 1 e 500 vagas."
    return {
        "modalidade": modalidade, "professor": professor,
        "inicio": inicio, "fim": fim, "capacidade": capacidade,
    }, bruto, None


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


def autenticado(view):
    @wraps(view)
    def verificar(*args, **kwargs):
        if g.usuario is None:
            flash("Faça login para continuar.", "warning")
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return verificar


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

        publica = request.endpoint in {"login", "cadastro"}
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
            .where(Reserva.confirmada.is_(True)).group_by(Reserva.turma_id)
        ).all())
        minhas = {}
        if g.usuario and g.usuario.perfil == "aluno":
            minhas = {r.turma_id: r.id for r in db.session.scalars(
                select(Reserva).join(Turma).where(
                    Reserva.usuario_id == g.usuario.id, Reserva.confirmada.is_(True),
                    Turma.inicio > agora(), Turma.inicio < fim,
                )
            )}
        return render_template(
            "index.html", turmas=turmas, ocupacao=ocupacao, minhas=minhas,
            semana=semana, anterior=semana-timedelta(days=7),
            proxima=semana+timedelta(days=7), fim_semana=(fim-timedelta(days=1)).date(),
            agora=agora(),
        )

    @app.get("/termos")
    def termos():
        return render_template("termos.html")

    @app.route("/cadastro", methods=["GET", "POST"])
    def cadastro():
        if g.usuario:
            return redirect(url_for("aluno" if g.usuario.perfil == "aluno" else "recepcao"))
        dados = {}
        if request.method == "POST":
            limpos, dados, erro = validar_dados_usuario(
                request.form, senha_campo="senha", confirmar_senha=True
            )
            if erro:
                flash(erro, "warning")
                return render_template("cadastro.html", dados=dados), 400
            if request.form.get("termos") != "1":
                flash("Você precisa aceitar os Termos de Uso e Privacidade (LGPD) para criar sua conta.", "warning")
                return render_template("cadastro.html", dados=dados), 400

            try:
                with transacao_escrita():
                    if db.session.scalar(select(Usuario).where(Usuario.email == limpos["email"])):
                        raise IntegrityError("email duplicado", {}, None)
                    usuario = Usuario(
                        nome=limpos["nome"],
                        email=limpos["email"],
                        perfil="aluno",
                        mensalidade="pendente",
                        telefone=limpos["telefone"],
                        termos_aceitos_em=agora(),
                    )
                    usuario.definir_senha(limpos["senha"])
                    db.session.add(usuario)
                    db.session.flush()
                    usuario_id = usuario.id
                iniciar_sessao(db.session.get(Usuario, usuario_id))
                flash("Cadastro realizado! Procure a recepção para ativar sua mensalidade.", "success")
                return redirect(url_for("aluno"))
            except IntegrityError:
                flash("Este e-mail já está cadastrado.", "warning")
                return render_template("cadastro.html", dados=dados), 409
            except OperationalError:
                flash("Banco ocupado no momento. Tente novamente em alguns segundos.", "warning")
                return render_template("cadastro.html", dados=dados), 503
        return render_template("cadastro.html", dados=dados)

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if g.usuario:
            return redirect(url_for("aluno" if g.usuario.perfil == "aluno" else "recepcao"))
        if request.method == "POST":
            email = request.form.get("email", "").strip().lower()
            senha = request.form.get("senha", "")
            usuario = db.session.scalar(select(Usuario).where(Usuario.email == email))
            if usuario and usuario.verificar_senha(senha):
                iniciar_sessao(usuario)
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

    @app.route("/perfil", methods=["GET", "POST"])
    @autenticado
    def perfil():
        usuario_id = g.usuario.id
        if request.method == "POST":
            limpos, _, erro = validar_dados_usuario(
                request.form, incluir_telefone=(g.usuario.perfil == "aluno")
            )
            if erro:
                flash(erro, "warning")
                return render_template("perfil.html"), 400

            try:
                with transacao_escrita():
                    conflito = db.session.scalar(
                        select(Usuario).where(Usuario.email == limpos["email"], Usuario.id != usuario_id)
                    )
                    if conflito is not None:
                        raise IntegrityError("email duplicado", {}, None)
                    usuario = db.session.get(Usuario, usuario_id)
                    usuario.nome = limpos["nome"]
                    usuario.email = limpos["email"]
                    if usuario.perfil == "aluno":
                        usuario.telefone = limpos["telefone"]
                g.usuario = db.session.get(Usuario, usuario_id)
                flash("Dados atualizados com sucesso.", "success")
                return redirect(url_for("perfil"))
            except IntegrityError:
                g.usuario = db.session.get(Usuario, usuario_id)
                flash("Este e-mail já está em uso por outra conta.", "warning")
                return render_template("perfil.html"), 409
            except OperationalError:
                g.usuario = db.session.get(Usuario, usuario_id)
                flash("Banco ocupado no momento. Tente novamente em alguns segundos.", "warning")
                return render_template("perfil.html"), 503
        return render_template("perfil.html")

    @app.post("/perfil/senha")
    @autenticado
    def alterar_senha():
        usuario_id = g.usuario.id
        senha_atual = request.form.get("senha_atual", "")
        nova_senha = request.form.get("nova_senha", "")
        confirmar = request.form.get("confirmar_senha", "")

        if not g.usuario.verificar_senha(senha_atual):
            flash("Senha atual incorreta.", "danger")
            return render_template("perfil.html"), 400
        if len(nova_senha) < 8:
            flash("A nova senha deve ter pelo menos 8 caracteres.", "warning")
            return render_template("perfil.html"), 400
        if nova_senha != confirmar:
            flash("A confirmação da nova senha não confere.", "warning")
            return render_template("perfil.html"), 400

        try:
            with transacao_escrita():
                usuario = db.session.get(Usuario, usuario_id)
                usuario.definir_senha(nova_senha)
            g.usuario = db.session.get(Usuario, usuario_id)
            flash("Senha atualizada com sucesso.", "success")
            return redirect(url_for("perfil"))
        except OperationalError:
            g.usuario = db.session.get(Usuario, usuario_id)
            flash("Banco ocupado no momento. Tente novamente em alguns segundos.", "warning")
            return render_template("perfil.html"), 503

    @app.post("/perfil/excluir")
    @acesso("aluno")
    def excluir_conta():
        usuario_id = g.usuario.id
        senha_atual = request.form.get("senha_atual", "")
        if not g.usuario.verificar_senha(senha_atual):
            flash("Informe sua senha atual corretamente para excluir a conta.", "danger")
            return render_template("perfil.html"), 400
        try:
            with transacao_escrita():
                usuario = db.session.get(Usuario, usuario_id)
                if usuario is not None:
                    db.session.delete(usuario)
            session.clear()
            g.usuario = None
            flash("Sua conta e seus dados cadastrais foram excluídos permanentemente.", "info")
            return redirect(url_for("index"))
        except OperationalError:
            g.usuario = db.session.get(Usuario, usuario_id)
            flash("Banco ocupado no momento. Tente novamente em alguns segundos.", "warning")
            return render_template("perfil.html"), 503

    @app.get("/aluno")
    @acesso("aluno")
    def aluno():
        reservas = db.session.scalars(
            select(Reserva).join(Turma).where(
                Reserva.usuario_id == g.usuario.id, Reserva.confirmada.is_(True),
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
                instante = agora()
                if turma.inicio <= instante:
                    raise RegraNegocio("Esta aula já começou. Escolha outro horário.")
                if reserva and reserva.confirmada:
                    raise RegraNegocio("Você já tem uma reserva nesta turma.")
                if usuario.mensalidade != "em_dia":
                    raise RegraNegocio("Mensalidade pendente. Procure a recepção para regularizar.")
                ocupadas = turma.total_ativas(instante)
                if ocupadas >= turma.capacidade:
                    raise RegraNegocio("Turma cheia. Não há vagas disponíveis.")
                if reserva:
                    reserva.confirmada = True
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
                instante = agora()
                if reserva.situacao(instante) == "cancelada":
                    raise RegraNegocio("Esta reserva já foi cancelada.")
                if reserva.turma.inicio <= instante:
                    raise RegraNegocio("Esta aula já começou e não pode mais ser cancelada.")
                reserva.confirmada = False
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
            Reserva.turma_id == t.id, Reserva.confirmada.is_(True)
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

    @app.get("/recepcao/turmas")
    @acesso("recepcao")
    def recepcao_turmas():
        filtro = request.args.get("filtro", "futuras")
        if filtro not in {"futuras", "todas", "passadas"}:
            abort(400, description="Filtro de turmas inválido.")
        inicio_hoje = datetime.combine(agora().date(), time.min)
        consulta = select(Turma)
        if filtro == "futuras":
            consulta = consulta.where(Turma.inicio >= inicio_hoje).order_by(Turma.inicio, Turma.modalidade)
        elif filtro == "passadas":
            consulta = consulta.where(Turma.inicio < inicio_hoje).order_by(Turma.inicio.desc(), Turma.modalidade)
        else:
            consulta = consulta.order_by(Turma.inicio, Turma.modalidade)
        turmas = db.session.scalars(consulta).all()
        ocupacao = dict(db.session.execute(
            select(Reserva.turma_id, func.count(Reserva.id))
            .where(Reserva.confirmada.is_(True)).group_by(Reserva.turma_id)
        ).all())
        return render_template("recepcao_turmas.html", turmas=turmas, ocupacao=ocupacao, filtro=filtro, agora=agora())

    @app.route("/recepcao/turmas/nova", methods=["GET", "POST"])
    @acesso("recepcao")
    def recepcao_turma_nova():
        dados = {
            "modalidade": "", "professor": "",
            "data": agora().date().isoformat(),
            "hora_inicio": "08:00", "hora_fim": "09:00", "capacidade": "10",
        }
        if request.method == "POST":
            limpos, bruto, erro = parsear_formulario_turma(request.form)
            dados = bruto
            if erro:
                flash(erro, "warning")
                return render_template("recepcao_turma_form.html", turma=None, dados=dados), 400
            try:
                with transacao_escrita():
                    existente = db.session.scalar(select(Turma).where(
                        Turma.modalidade == limpos["modalidade"],
                        Turma.inicio == limpos["inicio"],
                    ))
                    if existente is not None:
                        raise IntegrityError("turma duplicada", {}, None)
                    db.session.add(Turma(**limpos))
                flash("Turma criada com sucesso.", "success")
                return redirect(url_for("recepcao_turmas"))
            except IntegrityError:
                flash("Já existe uma turma dessa modalidade neste mesmo dia e horário.", "warning")
                return render_template("recepcao_turma_form.html", turma=None, dados=dados), 409
            except OperationalError:
                flash("Banco ocupado no momento. Tente novamente em alguns segundos.", "warning")
                return render_template("recepcao_turma_form.html", turma=None, dados=dados), 503
        return render_template("recepcao_turma_form.html", turma=None, dados=dados)

    @app.route("/recepcao/turmas/<int:turma_id>/editar", methods=["GET", "POST"])
    @acesso("recepcao")
    def recepcao_turma_editar(turma_id):
        turma = db.get_or_404(Turma, turma_id)
        dados = {
            "modalidade": turma.modalidade,
            "professor": turma.professor,
            "data": turma.inicio.date().isoformat(),
            "hora_inicio": turma.inicio.strftime("%H:%M"),
            "hora_fim": turma.fim.strftime("%H:%M"),
            "capacidade": str(turma.capacidade),
        }
        if request.method == "POST":
            limpos, bruto, erro = parsear_formulario_turma(request.form)
            dados = bruto
            if erro:
                flash(erro, "warning")
                return render_template("recepcao_turma_form.html", turma=turma, dados=dados), 400
            try:
                with transacao_escrita():
                    turma_db = db.get_or_404(Turma, turma_id)
                    instante = agora()
                    confirmadas = turma_db.total_confirmadas()
                    encerrada = turma_db.fim <= instante
                    if encerrada and confirmadas and limpos["fim"] > instante:
                        raise RegraNegocio("A aula já terminou. Crie outra turma para o novo horário.")
                    if limpos["capacidade"] < confirmadas:
                        motivo = "inscrições registradas" if encerrada else "reservas ativas"
                        raise RegraNegocio(
                            f"Não é possível reduzir a capacidade abaixo de {confirmadas} {motivo}."
                        )
                    conflito = db.session.scalar(select(Turma).where(
                        Turma.modalidade == limpos["modalidade"],
                        Turma.inicio == limpos["inicio"],
                        Turma.id != turma_id,
                    ))
                    if conflito is not None:
                        raise IntegrityError("turma duplicada", {}, None)
                    turma_db.modalidade = limpos["modalidade"]
                    turma_db.professor = limpos["professor"]
                    turma_db.inicio = limpos["inicio"]
                    turma_db.fim = limpos["fim"]
                    turma_db.capacidade = limpos["capacidade"]
                flash("Turma atualizada com sucesso.", "success")
                return redirect(url_for("recepcao_turmas"))
            except RegraNegocio as erro_negocio:
                turma = db.session.get(Turma, turma_id)
                flash(str(erro_negocio), "warning")
                return render_template("recepcao_turma_form.html", turma=turma, dados=dados), 400
            except IntegrityError:
                turma = db.session.get(Turma, turma_id)
                flash("Já existe outra turma dessa modalidade neste mesmo dia e horário.", "warning")
                return render_template("recepcao_turma_form.html", turma=turma, dados=dados), 409
            except OperationalError:
                turma = db.session.get(Turma, turma_id)
                flash("Banco ocupado no momento. Tente novamente em alguns segundos.", "warning")
                return render_template("recepcao_turma_form.html", turma=turma, dados=dados), 503
        return render_template("recepcao_turma_form.html", turma=turma, dados=dados)

    @app.post("/recepcao/turmas/<int:turma_id>/excluir")
    @acesso("recepcao")
    def recepcao_turma_excluir(turma_id):
        try:
            with transacao_escrita():
                turma = db.get_or_404(Turma, turma_id)
                ocupadas = turma.total_ativas(agora())
                if ocupadas > 0:
                    raise RegraNegocio("Não é possível excluir uma turma com reservas ativas.")
                db.session.delete(turma)
            flash("Turma excluída com sucesso.", "success")
        except RegraNegocio as erro:
            flash(str(erro), "warning")
        except OperationalError:
            flash("Banco ocupado no momento. Tente novamente em alguns segundos.", "warning")
        return redirect(url_for("recepcao_turmas"))

    @app.route("/recepcao/alunos/novo", methods=["GET", "POST"])
    @acesso("recepcao")
    def recepcao_aluno_novo():
        dados = {"nome": "", "email": "", "telefone": "", "mensalidade": "em_dia"}
        if request.method == "POST":
            status = request.form.get("mensalidade", "pendente")
            termos_ok = request.form.get("termos") == "1"
            limpos, dados, erro = validar_dados_usuario(request.form, senha_campo="senha")
            dados.update({"mensalidade": status, "termos": termos_ok})
            if erro:
                flash(erro, "warning")
                return render_template("recepcao_aluno_form.html", aluno=None, dados=dados), 400
            if status not in {"em_dia", "pendente"}:
                flash("Situação de mensalidade inválida.", "warning")
                return render_template("recepcao_aluno_form.html", aluno=None, dados=dados), 400

            try:
                with transacao_escrita():
                    if db.session.scalar(select(Usuario).where(Usuario.email == limpos["email"])):
                        raise IntegrityError("email duplicado", {}, None)
                    aluno = Usuario(
                        nome=limpos["nome"],
                        email=limpos["email"],
                        perfil="aluno",
                        mensalidade=status,
                        telefone=limpos["telefone"],
                        termos_aceitos_em=agora() if termos_ok else None,
                    )
                    aluno.definir_senha(limpos["senha"])
                    db.session.add(aluno)
                flash("Aluno cadastrado com sucesso.", "success")
                return redirect(url_for("recepcao"))
            except IntegrityError:
                flash("Este e-mail já está cadastrado.", "warning")
                return render_template("recepcao_aluno_form.html", aluno=None, dados=dados), 409
            except OperationalError:
                flash("Banco ocupado no momento. Tente novamente em alguns segundos.", "warning")
                return render_template("recepcao_aluno_form.html", aluno=None, dados=dados), 503
        return render_template("recepcao_aluno_form.html", aluno=None, dados=dados)

    @app.route("/recepcao/alunos/<int:usuario_id>/editar", methods=["GET", "POST"])
    @acesso("recepcao")
    def recepcao_aluno_editar(usuario_id):
        aluno = db.get_or_404(Usuario, usuario_id)
        if aluno.perfil != "aluno":
            abort(400, description="Selecione um aluno.")
        dados = {
            "nome": aluno.nome,
            "email": aluno.email,
            "telefone": aluno.telefone or "",
            "mensalidade": aluno.mensalidade,
        }
        if request.method == "POST":
            status = request.form.get("mensalidade", "pendente")
            limpos, dados, erro = validar_dados_usuario(request.form, senha_campo="nova_senha")
            dados["mensalidade"] = status
            if erro:
                flash(erro, "warning")
                return render_template("recepcao_aluno_form.html", aluno=aluno, dados=dados), 400
            if status not in {"em_dia", "pendente"}:
                flash("Situação de mensalidade inválida.", "warning")
                return render_template("recepcao_aluno_form.html", aluno=aluno, dados=dados), 400

            try:
                with transacao_escrita():
                    aluno_db = db.get_or_404(Usuario, usuario_id)
                    if aluno_db.perfil != "aluno":
                        abort(400, description="Selecione um aluno.")
                    conflito = db.session.scalar(select(Usuario).where(
                        Usuario.email == limpos["email"], Usuario.id != usuario_id
                    ))
                    if conflito is not None:
                        raise IntegrityError("email duplicado", {}, None)
                    aluno_db.nome = limpos["nome"]
                    aluno_db.email = limpos["email"]
                    aluno_db.telefone = limpos["telefone"]
                    aluno_db.mensalidade = status
                    if limpos["senha"]:
                        aluno_db.definir_senha(limpos["senha"])
                flash("Dados do aluno atualizados.", "success")
                return redirect(url_for("recepcao"))
            except IntegrityError:
                aluno = db.session.get(Usuario, usuario_id)
                flash("Este e-mail já está em uso por outra conta.", "warning")
                return render_template("recepcao_aluno_form.html", aluno=aluno, dados=dados), 409
            except OperationalError:
                aluno = db.session.get(Usuario, usuario_id)
                flash("Banco ocupado no momento. Tente novamente em alguns segundos.", "warning")
                return render_template("recepcao_aluno_form.html", aluno=aluno, dados=dados), 503
        return render_template("recepcao_aluno_form.html", aluno=aluno, dados=dados)

    @app.post("/recepcao/alunos/<int:usuario_id>/excluir")
    @acesso("recepcao")
    def recepcao_aluno_excluir(usuario_id):
        try:
            with transacao_escrita():
                aluno = db.get_or_404(Usuario, usuario_id)
                if aluno.perfil != "aluno":
                    abort(400, description="Selecione um aluno.")
                db.session.delete(aluno)
            flash("Aluno excluído com sucesso. Eventuais vagas reservadas foram liberadas.", "success")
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
