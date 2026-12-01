# Sistema de Gestão e Agendamento de Academia

Autor: Rafael Lucas Junqueira Brigagão (Matrícula: 2024000298)  
Disciplina: ECOT11A - Laboratório de Engenharia de Software I (UNIFEI)  
Professor: Edvard

## A ideia

O projeto é um sistema web simples para organizar as aulas coletivas de uma academia, tirando o agendamento do controle manual e do WhatsApp. A ideia é evitar confusão de horários e turmas lotadas: qualquer visitante consegue ver a grade da semana, os alunos entram na conta para reservar ou cancelar suas vagas e a recepção acompanha quem vai treinar no dia, além de controlar as mensalidades e o cadastro de turmas e alunos.

## Requisitos

- Grade semanal pública que mostra horários e vagas livres sem exigir login e sem expor dados dos alunos.
- Login com e-mail e senha salvos com hash e sessão que expira depois de 30 minutos sem uso.
- Reserva e cancelamento de aulas pelo aluno, com bloqueio automático quando a turma está cheia ou quando a mensalidade está pendente (o cancelamento continua liberado mesmo se estiver pendente).
- Cadastro de aluno com aceite dos termos de uso (LGPD), edição de perfil, troca de senha e opção de excluir a própria conta e os dados salvos.
- Painel da recepção para consultar a lista de alunos confirmados por dia, mudar a mensalidade entre em dia e pendente e criar, editar ou excluir turmas e alunos.
- Proteção contra dois alunos ocuparem a última vaga ao mesmo tempo (usando transação no SQLite) e contra exclusão de turmas que já têm reservas ativas.
- Tempo de resposta abaixo de 1,5 s para carregar a grade e abaixo de 2 s para confirmar ou cancelar reservas.

## Testes

Os testes ficam em `tests/test_app.py` e foram feitos para rodar tanto com `pytest` quanto com `unittest`. Ao todo são 34 testes usando bancos SQLite temporários separados, cobrindo os cenários planejados no documento: reserva e cancelamento, mensalidade pendente, turma lotada, disputa simultânea pela última vaga com duas threads, expiração de sessão, bloqueio de rotas por perfil, checagem de hash de senha, tempo de resposta, termos e exclusão de conta (LGPD) e o CRUD de turmas e alunos. Todos os 34 testes passaram sem falhas.
