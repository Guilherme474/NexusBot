# NEXUS BOT

Frontend do NEXUS BOT e adapters de corretoras.

## Estrutura
- `index.html` — interface atual do BOT.
- `backend/iq_option/` — adapter IQ Option separado do frontend.

Credenciais, tokens e arquivos `.env` não devem ser versionados.

## Isolamento multiusuário (proposta em revisão)

- O Bot solicita login no mesmo projeto Firebase do NEXUS Binary. A API valida
  a assinatura do ID token em cada rota e consulta o acesso comercial no Binary.
  O navegador não escolhe o UID usado para ler/gravar dados.
- Estados, histórico, sessões e configurações ficam em
  `/data/nexus_users/<sha256(uid)>/state.json`. Credenciais por corretora são
  criptografadas com `NEXUS_CREDENTIALS_KEY` em `credentials.enc` no mesmo
  diretório. O volume persistente em `/data` é obrigatório.
- Os arquivos legados `NEXUS_STATE_FILE` e `NEXUS_CREDENTIALS_FILE` ficam
  intocados. Não há migração automática porque não há prova de propriedade.
- IQ Option e Exnova usam instâncias de adapter distintas por UID. A Bullex
  exige a ponte v3 proposta na ramificação `codex/bullex-per-account-isolation`:
  cada conta usa um processo distinto para isolar as variáveis globais da SDK.
  As rotas `/v3/accounts/<sha256(uid)>` falham na ponte global antiga; atualizar
  só o Bot ou só a ponte não habilita operações Bullex.
- Uma ordem com resultado indeterminado no momento de um reinício bloqueia a
  reativação. Após sete minutos, o usuário pode conferir a corretora e zerar a
  sessão; o arquivo preserva a execução indeterminada na sessão arquivada.
- A interface pede login com a conta NEXUS novamente porque o domínio do Bot
  não compartilha a sessão Firebase do domínio do Binary. Nenhum arquivo do
  Binary é alterado.
- Ao entrar no Bot, o navegador registra uma sessão renovável Firebase no
  servidor, conferida contra o UID assinado e a autorização do Binary. O token
  de renovação é criptografado por usuário com `NEXUS_CREDENTIALS_KEY` em
  `cloud_session.enc`; cada sinal e cada entrada/Gale exigem validação atual,
  renovada a cada 60 segundos. A resposta de acesso degradado do Binary
  é recusada, mesmo quando há autorização antiga em cache. A revogação de sessão ou acesso no Binary
  bloqueia novas entradas após expirar a janela de validação. Falha no Binary
  ou Firebase bloqueia entradas até a verificação se restabelecer. O usuário
  pode sair da página e manter o Bot ligado; para parar, desative-o no painel.
- `NEXUS_FIREBASE_API_KEY` permite substituir a chave pública do projeto
  Firebase usada na renovação caso ela seja alterada.

Execute os testes simulados com `python -m pytest -q tests/test_multiuser.py`
no repositório após instalar FastAPI, httpx, pytest e as dependências do Bot.
Antes de liberar, ainda é necessário validar duas contas NEXUS reais, conexão
DEMO às corretoras, renovação/revogação e a ponte Bullex em ambiente de teste.
Não publique as duas ramificações separadamente: o protocolo da Bullex muda.

## Quotex — execução por sinais do Nexus Binary

- Selecione **Quotex** em Ajustes e conecte a conta com e-mail e senha. As credenciais usam o cofre criptografado por usuário já existente no Bot.
- O adapter de execução é independente dos adapters IQ Option, Exnova, Bullex e Safirion.
- O endpoint `POST /api/signal` aceita `source: "QUOTEX"` e só entrega esse sinal a usuários com Quotex selecionada e conectada. Sinais IQ não são enviados a uma sessão Quotex.
- O adapter usa PyQuotex (cliente WebSocket não oficial) e envia uma única mensagem de abertura por ordem. A conexão, autenticação, confirmação e liquidação precisam ser validadas em conta DEMO antes de qualquer uso real.
- A biblioteca upstream exige Python 3.12+. O CI usa a mesma versão.
- A integração não é uma API oficial da Quotex; mudanças de protocolo, bloqueios ou termos da plataforma podem interromper a conexão. Não habilite REAL sem validar o fluxo completo e o risco operacional.
