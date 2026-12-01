from datetime import datetime, time, timedelta

from sqlalchemy import select

from app import agora, create_app
from models import db, Reserva, Turma, Usuario


def popular(app):
    with app.app_context():
        db.create_all()
        contas = [
            ("Ana Aluna", "aluno@academia.test", "Aluno123!", "aluno", "em_dia", "(35) 99100-0001", None),
            ("Bruno Aluno", "pendente@academia.test", "Aluno123!", "aluno", "pendente", "(35) 99100-0002", None),
            ("Carla Aluna", "carla@academia.test", "Aluno123!", "aluno", "em_dia", "(35) 99100-0003", None),
            ("Equipe da Recepção", "recepcao@academia.test", "Recepcao123!", "recepcao", "em_dia", None, "REC-001"),
        ]
        usuarios = {}
        instante = agora()
        for nome, email, senha, perfil, status, telefone, matricula in contas:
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
        cheia = next(t for t in atuais if t.modalidade == "Alongamento" and t.inicio > agora())
        carla = usuarios["carla@academia.test"]
        existente = db.session.scalar(select(Reserva).where(
            Reserva.usuario_id == carla.id, Reserva.turma_id == cheia.id
        ))
        if existente is None:
            db.session.add(Reserva(usuario_id=carla.id, turma_id=cheia.id, criada_em=agora()))
        db.session.commit()
        print("Dados de teste adicionados. Contas existentes e suas senhas foram preservadas.")
        print("Aluno em dia: aluno@academia.test / Aluno123!")
        print("Aluno pendente: pendente@academia.test / Aluno123!")
        print("Recepção: recepcao@academia.test / Recepcao123!")


if __name__ == "__main__":
    popular(create_app())
