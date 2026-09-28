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
- IQ Option e Exnova usam instâncias de adapter distintas por UID. A ponte
  Bullex atual tem sessão global e está bloqueada para evitar ordens na conta
  errada. É necessário isolá-la antes de disponibilizar a corretora.
- Uma ordem com resultado indeterminado no momento de um reinício bloqueia a
  reativação. Após sete minutos, o usuário pode conferir a corretora e zerar a
  sessão; o arquivo preserva a execução indeterminada na sessão arquivada.
- A interface pede login com a conta NEXUS novamente porque o domínio do Bot
  não compartilha a sessão Firebase do domínio do Binary. Nenhum arquivo do
  Binary é alterado.
- A execução em nuvem exige validação recente da conta: a API renova uma
  autorização de até 60 segundos quando o usuário acessa o Bot. Sem essa
  validação, novas entradas são ignoradas, inclusive após reinício. Configuração
  e estado ligado/desligado permanecem salvos. Execução sem a página aberta
  requer uma forma própria de renovar e revogar o acesso no servidor.

Execute os testes simulados com `python -m pytest -q tests/test_multiuser.py`
no repositório após instalar FastAPI, httpx, pytest e as dependências do Bot.
Este trabalho ainda requer validação com contas NEXUS reais, o fluxo de acesso
comercial e o isolamento da ponte Bullex antes de liberar usuários.
