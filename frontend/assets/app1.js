// =====================================================================
// NEXUS BOT — lógica
//  1) Constantes e estado      5) Sinais, filtros e fila
//  2) Utilidades               6) Execução DEMO e REAL
//  3) Corretora (adaptador)    7) Interface
//  4) Segurança (limites)      8) Inicialização
// =====================================================================
// ---------- 1) Constantes e estado ----------
const CAMPOS_VAL = ['brokerSelect','brokerEmail','signalMarket','signalTimeframe','initialBalance','entryAmount','entryMode','entryPercent','galeMultiplier','recoveryLevel','lossRecoveryPct','stopWin','stopWinMode','stopWinPercent','stopLoss','stopLossMode','stopLossPercent','minPayout','postLossMode','maxRecoveryCycles'];
const CAMPOS_CHK = ['soundOn'];
const STORE_KEY = 'nexus_bot_v2';
let modo = 'demo';
let autoRealArmado = false;
let autoDemoAtivo = false;
let usuario_confirmou = false;
let ordem_real_preparada = null;
let enviando = false;
let fila = [];
let processandoFila = false;
let abaAtual = 'hist';
let avisoBot = '';
let storageOk = true;
let tickN = 0;
let diaAtual = null;
const idsEnviados = new Set();
const sinaisVistos = new Set();
const eventos = [];
function novaConta(initial){return {initial, trades:[], lastEntryTs:0};}
const contas = {demo: novaConta(1000), real: novaConta(1000)};
const conta = () => contas[modo];
let sinal = {pair:'EUR/USD OTC', direction:'CALL', time:'21:30', expiry:'M1'};
let veredito = null;
let cloudStatus = null;
let cloudSessions = [];
const conn = {ok:true, lat:0, falhas:0, ts:0};