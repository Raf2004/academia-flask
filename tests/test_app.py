from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
import io
from pathlib import Path
import tempfile
from threading import Barrier
import unittest
from unittest.mock import patch

from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError

from app import agora, create_app
from models import db, Reserva, Turma, Usuario
from seed import popular


class AcademiaTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        caminho = (Path(self.temp.name) / "test.db").as_posix()
        self.app = create_app({
            "TESTING": True, "SECRET_KEY": "chave-exclusiva-dos-testes",
            "SQLALCHEMY_DATABASE_URI": "sqlite:///" + caminho,
        })
        self.client = self.app.test_client()
        with self.app.app_context():
            db.create_all()
            for nome, email, perfil, status in [
                ("Aluno Um", "um@academia.test", "aluno", "em_dia"),
                ("Aluno Dois", "dois@academia.test", "aluno", "em_dia"),
                ("Aluno Pendente", "pendente@academia.test", "aluno", "pendente"),
                ("Recepção", "recepcao@academia.test", "recepcao", "em_dia"),
            ]:
                usuario = Usuario(nome=nome, email=email, perfil=perfil, mensalidade=status)
                usuario.definir_senha("Senha123!")
                db.session.add(usuario)
            inicio = agora() + timedelta(days=1)
            db.session.add(Turma(modalidade="Pilates", professor="Professor Teste",
                                inicio=inicio, fim=inicio+timedelta(hours=1), capacidade=1))
            db.session.commit()

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.engine.dispose()
        self.temp.cleanup()

    def login(self, email="um@academia.test", client=None):
        client = client or self.client
        client.get("/login")
        return self.post("/login", {"email": email, "senha": "Senha123!"}, client)

    def post(self, url, dados=None, client=None, follow=True):
        client = client or self.client
        with client.session_transaction() as sessao:
            token = sessao.get("csrf_token", "")
        return client.post(url, data={**(dados or {}), "csrf_token": token},
                           follow_redirects=follow)

    def total_ativas(self):
        with self.app.app_context():
            return db.session.scalar(select(func.count(Reserva.id)).where(Reserva.ativa.is_(True)))

    def test_grade_publica_sem_dados_dos_alunos(self):
        resposta = self.client.get("/")
        self.assertEqual(resposta.status_code, 200)
        self.assertIn("Grade de aulas", resposta.text)
        self.assertNotIn("um@academia.test", resposta.text)
        self.assertNotIn("Aluno Pendente", resposta.text)

    def test_login_invalido_e_hash(self):
        self.client.get("/login")
        resposta = self.post("/login", {"email": "um@academia.test", "senha": "errada"})
        self.assertEqual(resposta.status_code, 401)
        with self.app.app_context():
            usuario = db.session.get(Usuario, 1)
            self.assertNotEqual(usuario.senha_hash, "Senha123!")
            self.assertTrue(usuario.verificar_senha("Senha123!"))

    def test_reserva_confirmada_sem_duplicidade(self):
        self.login()
        self.assertIn("Reserva confirmada", self.post("/reservar/1").text)
        self.assertIn("já tem uma reserva", self.post("/reservar/1").text)
        self.assertEqual(self.total_ativas(), 1)

    def test_mensalidade_pendente_bloqueia_reserva(self):
        self.login("pendente@academia.test")
        self.assertIn("Procure a recepção", self.post("/reservar/1").text)
        self.assertEqual(self.total_ativas(), 0)

    def test_turma_cheia_bloqueia_segundo_aluno(self):
        self.login()
        self.post("/reservar/1")
        outro = self.app.test_client()
        self.login("dois@academia.test", outro)
        self.assertIn("Turma cheia", self.post("/reservar/1", client=outro).text)
        self.assertEqual(self.total_ativas(), 1)

    def test_cancelamento_pendente_repetido_e_nova_reserva(self):
        self.login()
        self.post("/reservar/1")
        with self.app.app_context():
            db.session.get(Usuario, 1).mensalidade = "pendente"
            db.session.commit()
        self.assertIn("vaga foi liberada", self.post("/cancelar/1").text)
        self.assertIn("já foi cancelada", self.post("/cancelar/1").text)
        self.assertEqual(self.total_ativas(), 0)
        with self.app.app_context():
            db.session.get(Usuario, 1).mensalidade = "em_dia"
            db.session.commit()
        self.assertIn("Reserva confirmada", self.post("/reservar/1").text)
        with self.app.app_context():
            self.assertEqual(db.session.scalar(select(func.count(Reserva.id))), 1)

    def test_aluno_nao_cancela_reserva_de_outro(self):
        self.login()
        self.post("/reservar/1")
        self.login("dois@academia.test", self.app.test_client())
        outro = self.app.test_client()
        self.login("dois@academia.test", outro)
        self.assertEqual(self.post("/cancelar/1", client=outro).status_code, 403)
        self.assertEqual(self.total_ativas(), 1)

    def test_visitante_precisa_de_login(self):
        resposta = self.client.post("/reservar/1")
        self.assertEqual(resposta.status_code, 302)
        self.assertTrue(resposta.location.endswith("/login"))
        self.assertEqual(self.total_ativas(), 0)

    def test_sessao_expirada_bloqueia_reserva(self):
        self.login()
        with self.client.session_transaction() as sessao:
            sessao["ultima_atividade"] = (datetime.now(timezone.utc)-timedelta(minutes=31)).timestamp()
        resposta = self.post("/reservar/1")
        self.assertIn("Sessão expirada", resposta.text)
        self.assertIn("Bem-vindo de volta", resposta.text)
        self.assertEqual(self.total_ativas(), 0)

    def test_controle_de_perfis(self):
        self.login()
        self.assertEqual(self.client.get("/admin").status_code, 403)
        self.assertEqual(self.client.get("/recepcao").status_code, 403)
        self.assertEqual(self.post("/recepcao/mensalidade/3", {"mensalidade": "em_dia"}).status_code, 403)
        outro = self.app.test_client()
        self.login("recepcao@academia.test", outro)
        self.assertEqual(outro.get("/aluno").status_code, 403)
        self.assertEqual(self.post("/reservar/1", client=outro).status_code, 403)

    def test_recepcao_atualiza_mensalidade_imediatamente(self):
        self.login("pendente@academia.test")
        outro = self.app.test_client()
        self.login("recepcao@academia.test", outro)
        self.assertEqual(outro.get("/recepcao").status_code, 200)
        self.post("/recepcao/mensalidade/3", {"mensalidade": "em_dia"}, outro)
        self.assertIn("Reserva confirmada", self.post("/reservar/1").text)
        with self.app.app_context():
            dia = db.session.get(Turma, 1).inicio.date().isoformat()
        self.assertIn("Aluno Pendente", outro.get("/recepcao?dia="+dia).text)

    def test_status_e_datas_invalidos(self):
        self.login("recepcao@academia.test")
        self.assertEqual(self.post("/recepcao/mensalidade/3", {"mensalidade": "gratuito"}).status_code, 400)
        self.assertEqual(self.client.get("/recepcao?dia=invalida").status_code, 400)
        self.assertEqual(self.client.get("/?semana=invalida").status_code, 400)

    def test_csrf_obrigatorio_e_metodos(self):
        self.client.get("/login")
        self.assertEqual(self.client.post("/login", data={"email": "um@academia.test"}).status_code, 400)
        self.login()
        self.assertEqual(self.client.post("/reservar/1").status_code, 400)
        self.assertEqual(self.client.post("/reservar/1", data={"csrf_token": "inválido"}).status_code, 400)
        self.assertEqual(self.client.get("/reservar/1").status_code, 405)
        self.assertEqual(self.client.get("/logout").status_code, 405)
        self.assertEqual(self.total_ativas(), 0)

    def test_aula_iniciada_e_reserva_inexistente(self):
        self.login()
        self.post("/reservar/1")
        with self.app.app_context():
            turma = db.session.get(Turma, 1)
            turma.inicio = agora()-timedelta(hours=2)
            turma.fim = agora()-timedelta(hours=1)
            db.session.commit()
        self.assertIn("já começou", self.post("/cancelar/1").text)
        self.assertEqual(self.post("/cancelar/999").status_code, 404)
        self.assertEqual(self.post("/reservar/999").status_code, 404)
        outro = self.app.test_client()
        self.login("dois@academia.test", outro)
        self.assertIn("já começou", self.post("/reservar/1", client=outro).text)

    def test_rollback_se_commit_falha(self):
        self.login()
        with patch.object(db.session, "commit", side_effect=OperationalError("commit", {}, Exception("falha simulada"))):
            resposta = self.post("/reservar/1")
        self.assertIn("Banco ocupado", resposta.text)
        self.assertEqual(self.total_ativas(), 0)
        self.assertIn("Reserva confirmada", self.post("/reservar/1").text)

    def test_concorrencia_na_ultima_vaga(self):
        barreira = Barrier(2)

        def disputar(email):
            client = self.app.test_client()
            self.login(email, client)
            barreira.wait(timeout=10)
            return self.post("/reservar/1", client=client).text

        with ThreadPoolExecutor(max_workers=2) as pool:
            respostas = list(pool.map(disputar, ["um@academia.test", "dois@academia.test"]))
        self.assertEqual(sum("Reserva confirmada!" in r for r in respostas), 1)
        self.assertEqual(sum("Turma cheia" in r for r in respostas), 1)
        self.assertEqual(self.total_ativas(), 1)

    def test_seed_nao_duplica_nem_sobrescreve_mensalidade(self):
        with redirect_stdout(io.StringIO()):
            popular(self.app)
        with self.app.app_context():
            aluno = db.session.scalar(select(Usuario).where(Usuario.email == "aluno@academia.test"))
            aluno.mensalidade = "pendente"
            db.session.commit()
            contagens = [db.session.scalar(select(func.count(modelo.id))) for modelo in (Usuario, Turma, Reserva)]
        with redirect_stdout(io.StringIO()):
            popular(self.app)
        with self.app.app_context():
            self.assertEqual(contagens, [db.session.scalar(select(func.count(modelo.id))) for modelo in (Usuario, Turma, Reserva)])
            self.assertEqual(db.session.scalar(select(Usuario).where(Usuario.email == "aluno@academia.test")).mensalidade, "pendente")

    def test_logout_encerra_sessao(self):
        self.login()
        self.post("/logout")
        self.assertEqual(self.client.get("/aluno").status_code, 302)


if __name__ == "__main__":
    unittest.main()
