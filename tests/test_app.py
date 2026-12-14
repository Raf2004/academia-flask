from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
import io
from pathlib import Path
import tempfile
from threading import Barrier
import time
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
            for nome, email, perfil, status, telefone, matricula in [
                ("Aluno Um", "um@academia.test", "aluno", "em_dia", "(35) 99000-0001", None),
                ("Aluno Dois", "dois@academia.test", "aluno", "em_dia", "(35) 99000-0002", None),
                ("Aluno Pendente", "pendente@academia.test", "aluno", "pendente", "(35) 99000-0003", None),
                ("Recepção", "recepcao@academia.test", "recepcao", "em_dia", None, "REC-TEST"),
            ]:
                usuario = Usuario(
                    nome=nome, email=email, perfil=perfil, mensalidade=status,
                    telefone=telefone, matricula_funcional=matricula, termos_aceitos_em=agora(),
                )
                usuario.definir_senha("Senha123!")
                db.session.add(usuario)
            inicio = (agora() + timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0)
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
            return db.session.scalar(select(func.count(Reserva.id)).join(Turma).where(
                Reserva.confirmada.is_(True), Turma.fim > agora()
            ))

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
        with self.app.app_context():
            reserva = db.session.get(Reserva, 1)
            self.assertEqual(reserva.situacao(reserva.turma.fim), "cancelada")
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

    def test_modelo_campos_lgpd_e_cascade(self):
        with self.app.app_context():
            db.session.query(Reserva).delete()
            db.session.query(Turma).delete()
            db.session.query(Usuario).delete()
            db.session.commit()
        with redirect_stdout(io.StringIO()):
            popular(self.app)
        with self.app.app_context():
            aluno = db.session.scalar(select(Usuario).where(Usuario.email == "aluno@academia.test"))
            recep = db.session.scalar(select(Usuario).where(Usuario.email == "recepcao@academia.test"))
            self.assertIsNotNone(aluno.telefone)
            self.assertIsNotNone(aluno.termos_aceitos_em)
            self.assertEqual(recep.matricula_funcional, "REC-001")
            carla = db.session.scalar(select(Usuario).where(Usuario.email == "carla@academia.test"))
            carla_id = carla.id
            self.assertGreaterEqual(len(carla.reservas), 1)
            db.session.delete(carla)
            db.session.commit()
            self.assertEqual(
                db.session.scalar(select(func.count(Reserva.id)).where(Reserva.usuario_id == carla_id)),
                0,
            )

    def test_termos_de_uso_publico(self):
        r = self.client.get("/termos")
        self.assertEqual(r.status_code, 200)
        self.assertIn("LGPD", r.text)
        self.assertIn("exclusão", r.text.lower())

    def test_cadastro_exige_csrf_termos_e_validacoes(self):
        self.client.get("/cadastro")
        self.assertEqual(self.client.post("/cadastro", data={"nome": "Novo"}).status_code, 400)
        r_sem_termos = self.post("/cadastro", {
            "nome": "Novo Aluno", "email": "novo@academia.test",
            "telefone": "(35) 99999-0000", "senha": "Senha123!", "confirmar_senha": "Senha123!",
        })
        self.assertEqual(r_sem_termos.status_code, 400)
        self.assertIn("aceitar os Termos", r_sem_termos.text)
        r_curta = self.post("/cadastro", {
            "nome": "Novo Aluno", "email": "novo@academia.test",
            "senha": "123", "confirmar_senha": "123", "termos": "1",
        })
        self.assertEqual(r_curta.status_code, 400)
        r_dif = self.post("/cadastro", {
            "nome": "Novo Aluno", "email": "novo@academia.test",
            "senha": "Senha123!", "confirmar_senha": "Outra123!", "termos": "1",
        })
        self.assertEqual(r_dif.status_code, 400)
        r_dup = self.post("/cadastro", {
            "nome": "Duplicado", "email": " UM@ACADEMIA.TEST ",
            "senha": "Senha123!", "confirmar_senha": "Senha123!", "termos": "1",
        })
        self.assertEqual(r_dup.status_code, 409)

    def test_cadastro_sucesso_loga_como_aluno_pendente(self):
        self.client.get("/cadastro")
        r = self.post("/cadastro", {
            "nome": "Diana Aluna", "email": "Diana@Academia.Test",
            "telefone": "(35) 98888-1111", "senha": "Senha123!",
            "confirmar_senha": "Senha123!", "termos": "1",
        })
        self.assertEqual(r.status_code, 200)
        self.assertIn("Minhas aulas", r.text)
        self.assertIn("Mensalidade pendente", r.text)
        with self.app.app_context():
            u = db.session.scalar(select(Usuario).where(Usuario.email == "diana@academia.test"))
            self.assertIsNotNone(u)
            self.assertEqual(u.perfil, "aluno")
            self.assertEqual(u.mensalidade, "pendente")
            self.assertEqual(u.telefone, "(35) 98888-1111")
            self.assertIsNotNone(u.termos_aceitos_em)

    def test_perfil_editar_dados_e_impedir_email_duplicado(self):
        self.assertEqual(self.client.get("/perfil").status_code, 302)
        self.login()
        self.assertEqual(self.client.get("/perfil").status_code, 200)
        r_mesmo = self.post("/perfil", {
            "nome": "Aluno Um Editado", "email": "um@academia.test", "telefone": "(35) 97777-2222",
        })
        self.assertEqual(r_mesmo.status_code, 200)
        self.assertIn("Dados atualizados", r_mesmo.text)
        r_dup = self.post("/perfil", {
            "nome": "Aluno Um", "email": " DOIS@ACADEMIA.TEST ", "telefone": "",
        })
        self.assertEqual(r_dup.status_code, 409)
        with self.app.app_context():
            u = db.session.get(Usuario, 1)
            self.assertEqual(u.nome, "Aluno Um Editado")
            self.assertEqual(u.telefone, "(35) 97777-2222")

    def test_perfil_alterar_senha(self):
        self.login()
        r_errada = self.post("/perfil/senha", {
            "senha_atual": "Errada123!", "nova_senha": "NovaSenha1!", "confirmar_senha": "NovaSenha1!",
        })
        self.assertEqual(r_errada.status_code, 400)
        r_curta = self.post("/perfil/senha", {
            "senha_atual": "Senha123!", "nova_senha": "123", "confirmar_senha": "123",
        })
        self.assertEqual(r_curta.status_code, 400)
        r_ok = self.post("/perfil/senha", {
            "senha_atual": "Senha123!", "nova_senha": "NovaSenha1!", "confirmar_senha": "NovaSenha1!",
        })
        self.assertEqual(r_ok.status_code, 200)
        self.assertIn("Senha atualizada", r_ok.text)
        with self.app.app_context():
            self.assertTrue(db.session.get(Usuario, 1).verificar_senha("NovaSenha1!"))

    def test_excluir_conta_aluno_libera_vaga_e_encerra_sessao(self):
        self.login()
        self.post("/reservar/1")
        self.assertEqual(self.total_ativas(), 1)
        r_errada = self.post("/perfil/excluir", {"senha_atual": "Errada123!"})
        self.assertEqual(r_errada.status_code, 400)
        self.assertEqual(self.total_ativas(), 1)
        r_ok = self.post("/perfil/excluir", {"senha_atual": "Senha123!"})
        self.assertEqual(r_ok.status_code, 200)
        self.assertIn("excluídos permanentemente", r_ok.text)
        self.assertEqual(self.total_ativas(), 0)
        self.assertEqual(self.client.get("/aluno").status_code, 302)
        with self.app.app_context():
            self.assertIsNone(db.session.get(Usuario, 1))

    def test_recepcao_nao_pode_autoexcluir_conta(self):
        self.login("recepcao@academia.test")
        r_get = self.client.get("/perfil")
        self.assertEqual(r_get.status_code, 200)
        self.assertIn("REC-TEST", r_get.text)
        self.assertEqual(self.post("/perfil/excluir", {"senha_atual": "Senha123!"}).status_code, 403)

    def test_crud_turmas_criar_editar_e_validacoes(self):
        self.login("recepcao@academia.test")
        amanha = (agora().date() + timedelta(days=2)).isoformat()
        self.assertEqual(self.client.get("/recepcao/turmas").status_code, 200)
        self.assertEqual(self.client.get("/recepcao/turmas/nova").status_code, 200)
        r_novo = self.post("/recepcao/turmas/nova", {
            "modalidade": "Spinning", "professor": "Carlos",
            "data": amanha, "hora_inicio": "09:00", "hora_fim": "10:00", "capacidade": "6",
        })
        self.assertEqual(r_novo.status_code, 200)
        self.assertIn("Spinning", r_novo.text)
        r_hora = self.post("/recepcao/turmas/nova", {
            "modalidade": "Yoga", "professor": "Bia",
            "data": amanha, "hora_inicio": "10:00", "hora_fim": "09:00", "capacidade": "5",
        })
        self.assertEqual(r_hora.status_code, 400)
        r_cap = self.post("/recepcao/turmas/nova", {
            "modalidade": "Yoga", "professor": "Bia",
            "data": amanha, "hora_inicio": "11:00", "hora_fim": "12:00", "capacidade": "0",
        })
        self.assertEqual(r_cap.status_code, 400)
        r_dup = self.post("/recepcao/turmas/nova", {
            "modalidade": "Spinning", "professor": "Outro",
            "data": amanha, "hora_inicio": "09:00", "hora_fim": "10:00", "capacidade": "5",
        })
        self.assertEqual(r_dup.status_code, 409)
        r_edit = self.post("/recepcao/turmas/2/editar", {
            "modalidade": "Spinning Intenso", "professor": "Carlos Silva",
            "data": amanha, "hora_inicio": "09:30", "hora_fim": "10:30", "capacidade": "10",
        })
        self.assertEqual(r_edit.status_code, 200)
        self.assertIn("Spinning Intenso", r_edit.text)

    def test_turma_nao_reduz_capacidade_nem_exclui_com_reserva_ativa(self):
        self.login()
        self.post("/reservar/1")
        recep = self.app.test_client()
        self.login("recepcao@academia.test", recep)
        r_exc = self.post("/recepcao/turmas/1/excluir", client=recep)
        self.assertIn("reservas ativas", r_exc.text)
        with self.app.app_context():
            t1 = db.session.get(Turma, 1)
            self.assertIsNotNone(t1)
            data_t1 = t1.inicio.date().isoformat()
            hi = t1.inicio.strftime("%H:%M")
            hf = t1.fim.strftime("%H:%M")
        aumento = self.post("/recepcao/turmas/1/editar", {
            "modalidade": "Pilates", "professor": "Professor Teste",
            "data": data_t1, "hora_inicio": hi, "hora_fim": hf, "capacidade": "2",
        }, client=recep)
        self.assertIn("Turma atualizada", aumento.text)
        aluno2 = self.app.test_client()
        self.login("dois@academia.test", aluno2)
        self.assertIn("Reserva confirmada", self.post("/reservar/1", client=aluno2).text)
        self.assertEqual(self.total_ativas(), 2)
        r_cap = self.post("/recepcao/turmas/1/editar", {
            "modalidade": "Pilates", "professor": "Professor Teste",
            "data": data_t1, "hora_inicio": hi, "hora_fim": hf, "capacidade": "1",
        }, client=recep)
        self.assertEqual(r_cap.status_code, 400)
        self.assertIn("reservas ativas", r_cap.text)

    def test_excluir_turma_com_apenas_reserva_cancelada_e_controle_perfil(self):
        self.login()
        self.post("/reservar/1")
        self.post("/cancelar/1")
        self.assertEqual(self.client.get("/recepcao/turmas").status_code, 403)
        self.assertEqual(self.post("/recepcao/turmas/1/excluir").status_code, 403)
        recep = self.app.test_client()
        self.login("recepcao@academia.test", recep)
        r_ok = self.post("/recepcao/turmas/1/excluir", client=recep)
        self.assertEqual(r_ok.status_code, 200)
        self.assertIn("Turma excluída", r_ok.text)
        with self.app.app_context():
            self.assertIsNone(db.session.get(Turma, 1))

    def test_crud_alunos_recepcao_criar_editar_excluir(self):
        self.login()
        self.post("/reservar/1")
        recep = self.app.test_client()
        self.login("recepcao@academia.test", recep)
        self.assertEqual(recep.get("/recepcao/alunos/novo").status_code, 200)
        r_novo = self.post("/recepcao/alunos/novo", {
            "nome": "Eduardo Novo", "email": "edu@academia.test",
            "telefone": "(35) 91234-5678", "senha": "Senha123!", "mensalidade": "em_dia",
        }, client=recep)
        self.assertEqual(r_novo.status_code, 200)
        self.assertIn("Eduardo Novo", r_novo.text)
        r_edit = self.post("/recepcao/alunos/1/editar", {
            "nome": "Aluno Um Atualizado", "email": "um@academia.test",
            "telefone": "(35) 90000-1111", "mensalidade": "pendente",
        }, client=recep)
        self.assertEqual(r_edit.status_code, 200)
        self.assertIn("Aluno Um Atualizado", r_edit.text)
        r_dup = self.post("/recepcao/alunos/1/editar", {
            "nome": "Aluno Um", "email": "EDU@ACADEMIA.TEST",
            "telefone": "", "mensalidade": "em_dia",
        }, client=recep)
        self.assertEqual(r_dup.status_code, 409)
        r_exc = self.post("/recepcao/alunos/1/excluir", client=recep)
        self.assertEqual(r_exc.status_code, 200)
        self.assertEqual(self.total_ativas(), 0)
        with self.app.app_context():
            self.assertIsNone(db.session.get(Usuario, 1))
        self.assertEqual(self.post("/recepcao/alunos/4/excluir", client=recep).status_code, 400)
        self.assertEqual(recep.get("/recepcao/alunos/4/editar").status_code, 400)

    def test_aluno_nao_acessa_crud_alunos_recepcao(self):
        self.login()
        self.assertEqual(self.client.get("/recepcao/alunos/novo").status_code, 403)
        self.assertEqual(self.client.get("/recepcao/alunos/2/editar").status_code, 403)
        self.assertEqual(self.post("/recepcao/alunos/2/excluir").status_code, 403)

    def test_desempenho_grade_e_reserva_t11(self):
        with redirect_stdout(io.StringIO()):
            popular(self.app)
        tempos = []
        for _ in range(10):
            inicio = time.perf_counter()
            r_grade = self.client.get("/")
            tempos.append(time.perf_counter() - inicio)
            self.assertEqual(r_grade.status_code, 200)
        self.assertLess(max(tempos), 1.5)
        self.assertNotIn("REC-001", r_grade.text)
        self.assertNotIn("REC-TEST", r_grade.text)
        self.assertNotIn("aluno@academia.test", r_grade.text)
        self.assertNotIn("(35)", r_grade.text)
        self.assertNotIn("Carla Aluna", r_grade.text)
        self.assertNotIn("Equipe da Recepção", r_grade.text)

        self.login()
        inicio = time.perf_counter()
        reserva = self.post("/reservar/1")
        tempo_reserva = time.perf_counter() - inicio
        self.assertIn("Reserva confirmada", reserva.text)
        self.assertLess(tempo_reserva, 2.0)

        inicio = time.perf_counter()
        painel = self.client.get("/aluno")
        tempo_painel = time.perf_counter() - inicio
        self.assertEqual(painel.status_code, 200)
        self.assertIn("Cancelar reserva", painel.text)
        self.assertLess(tempo_painel, 1.5)

        with self.app.app_context():
            reserva_id = db.session.scalar(select(Reserva.id).where(Reserva.turma_id == 1))
        inicio = time.perf_counter()
        cancelamento = self.post(f"/cancelar/{reserva_id}")
        tempo_cancelamento = time.perf_counter() - inicio
        self.assertIn("vaga foi liberada", cancelamento.text)
        self.assertLess(tempo_cancelamento, 2.0)
        print(f"T11 (ms) | grade: média {sum(tempos) / len(tempos) * 1000:.2f}, máximo {max(tempos) * 1000:.2f}"
              f" | painel: {tempo_painel * 1000:.2f} | reserva: {tempo_reserva * 1000:.2f}"
              f" | cancelamento: {tempo_cancelamento * 1000:.2f}")

    def test_conclusao_preserva_lista_e_permite_excluir_turma(self):
        self.login()
        self.post("/reservar/1")
        recep = self.app.test_client()
        self.login("recepcao@academia.test", recep)
        with self.app.app_context():
            reserva = db.session.get(Reserva, 1)
            fim = reserva.turma.fim
            self.assertEqual(reserva.situacao(fim - timedelta(seconds=1)), "ativa")
            self.assertEqual(reserva.situacao(fim), "concluída")
            self.assertEqual(reserva.turma.total_ativas(fim), 0)
        with patch("app.agora", return_value=fim - timedelta(minutes=5)):
            self.assertIn("reservas ativas", self.post("/recepcao/turmas/1/excluir", client=recep).text)
        with patch("app.agora", return_value=fim):
            self.assertIn("Aula encerrada", self.client.get("/").text)
            self.assertNotIn("Cancelar reserva", self.client.get("/aluno").text)
            lista = recep.get("/recepcao").text
            self.assertIn("<li>Aluno Um</li>", lista)
            self.assertIn("Turma excluída", self.post("/recepcao/turmas/1/excluir", client=recep).text)
        with self.app.app_context():
            self.assertIsNone(db.session.get(Reserva, 1))
            self.assertIsNone(db.session.get(Turma, 1))

    def test_remarcacao_nao_reativa_reserva_concluida(self):
        self.login()
        self.post("/reservar/1")
        recep = self.app.test_client()
        self.login("recepcao@academia.test", recep)
        with self.app.app_context():
            fim = db.session.get(Turma, 1).fim
        with patch("app.agora", return_value=fim):
            resposta = self.post("/recepcao/turmas/1/editar", {
                "modalidade": "Pilates", "professor": "Professor Teste",
                "data": (fim.date() + timedelta(days=1)).isoformat(),
                "hora_inicio": "10:00", "hora_fim": "11:00", "capacidade": "1",
            }, client=recep)
            self.assertEqual(resposta.status_code, 400)
            self.assertIn("Crie outra turma", resposta.text)
            self.assertNotIn("Cancelar reserva", self.client.get("/aluno").text)

    def test_seed_respeita_lotacao_apos_troca_de_email(self):
        with redirect_stdout(io.StringIO()):
            popular(self.app)
        with self.app.app_context():
            reserva = db.session.scalar(select(Reserva))
            turma_id = reserva.turma_id
            reserva.usuario.email = "novoemail@academia.test"
            db.session.commit()
        with redirect_stdout(io.StringIO()):
            popular(self.app)
        with self.app.app_context():
            turma = db.session.get(Turma, turma_id)
            self.assertEqual(turma.total_confirmadas(), 1)
            self.assertEqual(turma.reservas[0].usuario.email, "novoemail@academia.test")

    def test_seed_reconhece_recepcao_pela_matricula(self):
        with self.app.app_context():
            db.session.get(Usuario, 4).email = "outra.recepcao@academia.test"
            db.session.commit()
        with redirect_stdout(io.StringIO()):
            popular(self.app)
        with self.app.app_context():
            recep = db.session.scalar(select(Usuario).where(Usuario.matricula_funcional == "REC-001"))
            recep.email = "balcao@academia.test"
            identificador = recep.id
            db.session.commit()
        with redirect_stdout(io.StringIO()):
            popular(self.app)
        with self.app.app_context():
            self.assertEqual(db.session.get(Usuario, identificador).email, "balcao@academia.test")
            self.assertEqual(db.session.scalar(select(func.count(Usuario.id)).where(
                Usuario.matricula_funcional == "REC-001"
            )), 1)

    def test_recepcao_turmas_filtro_futuras_todas_passadas(self):
        with self.app.app_context():
            ontem = agora() - timedelta(days=1)
            db.session.add(Turma(
                modalidade="Aula Passada", professor="Prof Antigo",
                inicio=ontem, fim=ontem + timedelta(hours=1), capacidade=5,
            ))
            db.session.commit()
        self.login("recepcao@academia.test")
        r_padrao = self.client.get("/recepcao/turmas")
        self.assertEqual(r_padrao.status_code, 200)
        self.assertIn("Pilates", r_padrao.text)
        self.assertNotIn("Aula Passada", r_padrao.text)
        r_passadas = self.client.get("/recepcao/turmas?filtro=passadas")
        self.assertEqual(r_passadas.status_code, 200)
        self.assertIn("Aula Passada", r_passadas.text)
        self.assertNotIn("Pilates", r_passadas.text)
        r_todas = self.client.get("/recepcao/turmas?filtro=todas")
        self.assertEqual(r_todas.status_code, 200)
        self.assertIn("Aula Passada", r_todas.text)
        self.assertIn("Pilates", r_todas.text)
        self.assertEqual(self.client.get("/recepcao/turmas?filtro=invalido").status_code, 400)

    def test_recepcao_cadastro_aluno_registra_termos_apenas_quando_confirmado(self):
        self.login("recepcao@academia.test")
        self.post("/recepcao/alunos/novo", {
            "nome": "Sem Termo", "email": "semtermo@academia.test",
            "telefone": "", "senha": "Senha123!", "mensalidade": "em_dia",
        })
        self.post("/recepcao/alunos/novo", {
            "nome": "Com Termo", "email": "comtermo@academia.test",
            "telefone": "", "senha": "Senha123!", "mensalidade": "em_dia", "termos": "1",
        })
        with self.app.app_context():
            u_sem = db.session.scalar(select(Usuario).where(Usuario.email == "semtermo@academia.test"))
            u_com = db.session.scalar(select(Usuario).where(Usuario.email == "comtermo@academia.test"))
            self.assertIsNone(u_sem.termos_aceitos_em)
            self.assertIsNotNone(u_com.termos_aceitos_em)


if __name__ == "__main__":
    unittest.main()
