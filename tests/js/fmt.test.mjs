// Formatação da interface (pt-BR). Opcional: roda com `node --test tests/js` se o Node.js estiver instalado.
import test from "node:test";
import assert from "node:assert/strict";
import * as fmt from "../../web/js/fmt.js";

test("valor ausente vira travessão, nunca zero", () => {
  for (const fn of [fmt.ms, fmt.pct, fmt.mbps, fmt.rate, fmt.bytes, fmt.duration, fmt.ago, fmt.clock, fmt.when, fmt.upcoming]) {
    assert.equal(fn(null), "—");
    assert.equal(fn(undefined), "—");
  }
  assert.equal(fmt.num(NaN), "—");
});

test("latência: uma casa abaixo de 10 ms, inteiro acima", () => {
  assert.equal(fmt.ms(3.44), "3,4 ms");
  assert.equal(fmt.ms(17.6), "18 ms");
  assert.equal(fmt.ms(0), "0,0 ms");
});

test("velocidade e percentuais usam vírgula decimal", () => {
  assert.equal(fmt.mbps(4.257), "4,26 Mbps");
  assert.equal(fmt.mbps(48.26), "48,3 Mbps");
  assert.equal(fmt.mbps(475.3), "475 Mbps");
  assert.equal(fmt.pct(2.345), "2,3%");
  assert.equal(fmt.pct(99.987, 2), "99,99%");
});

test("taxa e volume escolhem a unidade", () => {
  assert.equal(fmt.rate(950), "950 bps");
  assert.equal(fmt.rate(48_000), "48 kbps");
  assert.equal(fmt.rate(12_400_000), "12,4 Mbps");
  assert.equal(fmt.rate(1_250_000_000), "1,25 Gbps");
  assert.equal(fmt.bytes(1_500_000), "1,5 MB");
  assert.equal(fmt.bytes(2_340_000_000), "2,34 GB");
});

test("duração legível", () => {
  assert.equal(fmt.duration(42), "42 s");
  assert.equal(fmt.duration(174), "2 min 54 s");
  assert.equal(fmt.duration(1800), "30 min");
  assert.equal(fmt.duration(3 * 3600 + 120), "3 h 2 min");
  assert.equal(fmt.duration(86400), "1 dia");
  assert.equal(fmt.duration(2 * 86400 + 5 * 3600), "2 dias 5 h");
});

test("tempo relativo", () => {
  const now = 1_800_000_000_000;
  assert.equal(fmt.ago(now - 2000, now), "agora");
  assert.equal(fmt.ago(now - 90_000, now), "há 1 min 30 s");
});

test("rótulo de eixo usa as casas que o passo exige", () => {
  assert.equal(fmt.tick(0.75, 0.25), "0,75");
  assert.equal(fmt.tick(2.5, 0.5), "2,5");
  assert.equal(fmt.tick(40, 10), "40");
  assert.equal(fmt.tick(1500, 500), "1.500");
});

test("plural e host", () => {
  assert.equal(fmt.plural(1, "queda", "quedas"), "1 queda");
  assert.equal(fmt.plural(3, "queda", "quedas"), "3 quedas");
  assert.equal(fmt.host("https://www.google.com/generate_204"), "www.google.com");
  assert.equal(fmt.host("não é url"), "não é url");
});

test("nome da interface: não repete quando o adaptador já se chama como o tipo (Windows)", () => {
  assert.equal(fmt.ifaceLabel({ kind_label: "Wi-Fi", interface: "en0" }), "Wi-Fi (en0)");
  assert.equal(fmt.ifaceLabel({ kind_label: "Wi-Fi", interface: "Wi-Fi" }), "Wi-Fi");
  assert.equal(fmt.ifaceLabel({ kind_label: "Wi-Fi", interface: "WiFi" }), "Wi-Fi");
  assert.equal(fmt.ifaceLabel({ kind_label: "Ethernet", interface: "Ethernet 2" }), "Ethernet (Ethernet 2)");
  assert.equal(fmt.ifaceLabel({ interface: null }), "Rede");
});
