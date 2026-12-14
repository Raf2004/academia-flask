from datetime import datetime, time, timedelta

from sqlalchemy import select

from app import agora, create_app, transacao_escrita
from models import db, Reserva, Turma, Usuario


def popular(app):
    with app.app_context():
        db.create_all()
        with transacao_escrita():
            novas = criar_exemplos()
        print("Dados de exemplo carregados. As contas existentes foram preservadas.")
        for perfil, email, senha in novas:
            print(f"Nova conta ({perfil}): {email} / {senha}")


def criar_exemplos():
    contas = [
        ("Ana Aluna", "aluno@academia.test", "Aluno123!", "aluno", "em_dia", "(35) 99100-0001", None),
        ("Bruno Aluno", "pendente@academia.test", "Aluno123!", "aluno", "pendente", "(35) 99100-0002", None),
        ("Carla Aluna", "carla@academia.test", "Aluno123!", "aluno", "em_dia", "(35) 99100-0003", None),
        ("Equipe da Recepção", "recepcao@academia.test", "Recepcao123!", "recepcao", "em_dia", None, "REC-001"),
    ]
    usuarios = {}
    novas = []
    instante = agora()
    for nome, email, senha, perfil, status, telefone, matricula in contas:
        usuario = None
        if matricula:
            usuario = db.session.scalar(select(Usuario).where(Usuario.matricula_funcional == matricula))
        if usuario is None:
            usuario = db.session.scalar(select(Usuario).where(Usuario.email == email))
        if usuario is None:
            usuario = Usuario(
                nome=nome,
                email=email,
                perfil=perfil,
                mensalidade=status,
                telefone=telefone,
                matricula_funcional=matricula,
                termos_aceitos_em=instante,
            )
            usuario.definir_senha(senha)
            db.session.add(usuario)
            novas.append((perfil, email, senha))
        usuarios[email] = usuario
    db.session.flush()

    atuais = []
    hoje = instante.date()
    horarios = [("Pilates", "Marina", 8, 4),
                ("Funcional", "Pedro", 18, 8),
                ("Alongamento", "Lúcia", 20, 1)]
    for deslocamento in range(14):
        dia = hoje + timedelta(days=deslocamento)
        for modalidade, professor, hora, capacidade in horarios:
            inicio = datetime.combine(dia, time(hour=hora))
            turma = db.session.scalar(select(Turma).where(
                Turma.modalidade == modalidade, Turma.inicio == inicio
            ))
            if turma is None:
                turma = Turma(modalidade=modalidade, professor=professor,
                              inicio=inicio, fim=inicio+timedelta(hours=1),
                              capacidade=capacidade)
                db.session.add(turma)
            atuais.append(turma)
    db.session.flush()
    turma = next(t for t in atuais if t.modalidade == "Alongamento" and t.inicio > instante)
    carla = usuarios["carla@academia.test"]
    existente = db.session.scalar(select(Reserva).where(
        Reserva.usuario_id == carla.id, Reserva.turma_id == turma.id
    ))
    if (existente is None and carla.perfil == "aluno" and carla.mensalidade == "em_dia"
            and turma.total_ativas(instante) < turma.capacidade):
        db.session.add(Reserva(usuario_id=carla.id, turma_id=turma.id, criada_em=instante))
    return novas


if __name__ == "__main__":
    popular(create_app())
