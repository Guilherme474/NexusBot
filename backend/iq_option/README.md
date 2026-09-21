# NEXUS IQ Option Adapter
Backend isolado para o NEXUS BOT. Usa a biblioteca comunitária `iqoptionapi` (não oficial).

## Segurança
- Credenciais são mantidas somente em memória neste adapter; não são gravadas em arquivo.
- Coloque o serviço atrás de HTTPS/autenticação antes de expor na internet.
- REAL está implementado estruturalmente, mas bloqueado por padrão. Para habilitar conscientemente: `NEXUS_ENABLE_REAL=true`.

## Reconexão
Watchdog verifica a conexão a cada 5 s. Em queda, tenta reconectar com backoff 2, 4, 8... até 60 s, reautentica e restaura PRACTICE/REAL.
Mudanças incompatíveis no protocolo da IQ Option exigem atualização do adapter/biblioteca; reconexão não reescreve protocolo automaticamente.

## Executar
`pip install -r requirements.txt`
`uvicorn main:app --host 0.0.0.0 --port 8000`

Endpoints: `/health`, `/iqoption/connect`, `/iqoption/status`, `/iqoption/disconnect`, `/iqoption/order`.
