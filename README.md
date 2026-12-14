# Sistema de Gestão e Agendamento de Academia

Autor: Rafael Lucas Junqueira Brigagão (Matrícula: 2024000298)  
Disciplina: ECOT11A - Laboratório de Engenharia de Software I (UNIFEI)  
Professor: Edvard

## A ideia

A academia organizava as reservas de aulas pelo WhatsApp. Quando alguém cancelava ou pedia uma vaga, a recepção precisava conferir a lista e atualizar a lotação da turma à mão.

O sistema reúne os horários e as reservas em uma grade semanal. Qualquer pessoa pode consultar as aulas. Depois de entrar na conta, o aluno pode reservar uma vaga, cancelar a reserva e ver suas próximas aulas.

## Requisitos

- A grade pública mostra os horários e as vagas disponíveis sem identificar os alunos.
- O aluno cria a conta após aceitar os termos de uso. Ele pode editar seus dados, trocar a senha e excluir a conta.
- O login usa e-mail e senha. O sistema armazena o hash da senha e encerra a sessão após 30 minutos de inatividade.
- Só é possível reservar antes do início da aula, com a mensalidade em dia e vaga disponível. Se dois alunos disputarem a última vaga, apenas um consegue reservar.
- O aluno pode cancelar até o início da aula, mesmo que a mensalidade esteja pendente.
- A recepção gerencia alunos e turmas, atualiza a situação das mensalidades e consulta a lista de inscritos de cada dia.
- A recepção só pode excluir uma turma com reservas confirmadas depois que a aula terminar. Para repetir uma aula encerrada com inscritos, é preciso cadastrar uma nova turma.

## Testes

Os 38 testes em `tests/test_app.py` usam bancos SQLite temporários. Eles cobrem o cadastro, as permissões de acesso, a disputa pela última vaga e o que acontece com as reservas quando a aula termina.

Para ver os tempos da grade, do painel, da reserva e do cancelamento, acrescente `-s -k t11` ao comando do pytest indicado abaixo.

## Como rodar

Instale o Python 3.10 ou superior e abra o terminal na pasta que contém o arquivo `app.py`. O comando `seed.py` cria as turmas de exemplo e mostra os dados de acesso das contas novas.

### Windows (PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe seed.py
.\.venv\Scripts\python.exe app.py
```

Se o Windows não reconhecer o comando `python`, use `py -3 -m venv .venv` no primeiro passo.

Para executar os testes, use este comando em outro terminal na mesma pasta.

```powershell
.\.venv\Scripts\pytest.exe -v
```

### Linux ou macOS

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python seed.py
.venv/bin/python app.py
```

Para executar os testes, use este comando em outro terminal na mesma pasta.

```bash
.venv/bin/pytest -v
```

Com o servidor em execução, acesse http://127.0.0.1:5000 no navegador. Se as aulas da semana já tiverem começado ou estiverem lotadas, clique em **Próxima semana**.
