const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

test("Quotex UI signals are cloud-managed and never enter the local IQ order queue", () => {
  const source = fs.readFileSync(path.join(__dirname, "../frontend/assets/app5.js"), "utf8");
  const start = source.indexOf("async function receberSinal(raw)");
  const end = source.indexOf("\nglobalThis.NEXUS_BOT_RECEIVE_SIGNAL", start);
  assert.ok(start >= 0 && end > start, "signal receiver must exist");
  const receiver = source.slice(start, end);
  assert.match(receiver, /signal_source_mismatch/);
  assert.match(receiver, /source==='QUOTEX'/);
  assert.match(receiver, /cloudManaged:true/);
  assert.ok(receiver.indexOf("cloudManaged:true") < receiver.indexOf("const ativo="),
    "Quotex must exit before the local queue/execution path");
});


test("Quotex cannot fall through to legacy IQ Option order/result endpoints", () => {
  const source = fs.readFileSync(path.join(__dirname, "../frontend/assets/app3.js"), "utf8");
  assert.match(source, /Ordens Quotex são executadas exclusivamente pelo Nexus Cloud/);
  assert.match(source, /Resultados Quotex são acompanhados pelo Nexus Cloud/);
});
