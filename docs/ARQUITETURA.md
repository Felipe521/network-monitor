# Arquitetura

O Network Monitor é um processo Python único que faz as medições, guarda o
histórico e serve a interface. O navegador só exibe: nenhuma medição depende dele.

```
┌───────────────────────── python3 -m netmon ─────────────────────────┐
│                                                                     │
│  Coletores (uma thread cada)          Banco local                   │
│  ping · tráfego · rede · DNS ·  ───►  SQLite (data/netmon.db)       │
│  serviços · rotina                                                  │
│        │                                   ▲                        │
│        ▼                                   │                        │
│  Estado atual + barramento  ───►  Servidor HTTP em 127.0.0.1:8765   │
│  de eventos em memória            API JSON · SSE · arquivos da web  │
└─────────────────────────────────────────────┬───────────────────────┘
                                              │
                                   Navegador (HTML/CSS/JS)
```

Escolhas que orientaram o desenho:

- **Só a biblioteca padrão do Python** (compatível com 3.9, a versão que vem com
  as ferramentas da Apple) e **interface sem etapa de compilação**. Não há
  `pip install`, `npm install` nem dependência de CDN: copiar a pasta basta.
- **macOS e Windows no mesmo código.** O que depende do sistema fica atrás de
  funções com o mesmo formato de retorno (`system/osinfo.py` decide qual usar).
  No Windows tudo vem da API do sistema por `ctypes`, sem depender do idioma.
- **Medição no backend.** Ping por ICMP, DNS por UDP, leitura de rota, interface,
  Wi-Fi e contadores de tráfego exigem o sistema operacional e são feitos pelo
  processo Python.
- **Custo baixo.** Cada coletor dorme entre ciclos; as sondas de ping de um ciclo
  saem pelo mesmo socket; o histórico longo é guardado já agregado por minuto.

## Estrutura de pastas

```
Iniciar Network Monitor.command   iniciador de dois cliques (macOS)
Iniciar Network Monitor.bat       iniciador de dois cliques (Windows)
netmon/                           backend
  __main__.py                     linha de comando
  app.py                          montagem, instância única, encerramento
  config.py                       padrões, validação e persistência das configurações
  storage.py                      SQLite: esquema, gravação, agregação, consultas
  server.py                       API JSON, SSE e arquivos estáticos
  bus.py                          barramento de eventos em memória
  stats.py                        jitter, perda, percentis, nota de qualidade
  diagnostics.py                  regras de diagnóstico
  reports.py                      resumo do período e exportação CSV
  tools.py                        verificação imediata (rajada de ping, DNS, traceroute)
  backup.py                       cópia de segurança do banco (python -m netmon.backup)
  logging_setup.py, paths.py
  monitor/
    engine.py                     agenda os coletores e mantém o retrato atual
    connectivity.py               máquina de estados Online / Instável / Offline
    alerts.py                     alertas com persistência mínima e intervalo entre repetições
  probes/
    icmp.py                       ping por socket ICMP, com horário de chegada do kernel (reserva: /sbin/ping)
    icmp_win.py                   ping e traceroute no Windows (IcmpSendEcho)
    dns.py                        consulta DNS direta a um resolvedor
    http.py                       verificação HTTPS de um serviço
    tcp.py                        conexão TCP de reserva quando o ICMP é bloqueado
  speedtest/
    cloudflare.py                 motor principal (speed.cloudflare.com)
    apple.py                      motor de reserva (/usr/bin/networkQuality)
    runner.py                     fila, agendamento automático, reserva, gravação
  devices/
    scanner.py                    inventário da rede local (ping + ARP + nomes)
    oui.py                        base de fabricantes da IEEE
  system/
    osinfo.py                     qual sistema é este (macOS ou Windows)
    netinfo.py                    rota, interface, IPs, DNS do sistema, IP público
    win_net.py                    o mesmo no Windows (GetBestRoute, GetAdaptersAddresses, GetIfEntry2)
    wifi.py, wifi_helper.py       leitura do Wi-Fi pelo CoreWLAN
    win_wifi.py                   leitura do Wi-Fi no Windows (wlanapi)
    traffic.py                    contadores de bytes da interface
    notify.py                     notificações do macOS e do Windows
    winconsole.py                 encerramento limpo ao fechar a janela no Windows
    cmd.py                        execução de comandos do sistema com tempo limite
web/                              interface
  index.html, css/app.css
  js/app.js                       navegação, barra lateral, tema, avisos
  js/store.js, api.js             estado no navegador, chamadas à API e fluxo SSE
  js/charts.js                    gráficos em canvas (sem biblioteca externa)
  js/pages/*.js                   uma página por arquivo
scripts/                          testes, cópia de segurança, início automático (.sh e .bat)
.github/workflows/testes.yml      testes no Windows e no macOS a cada envio ao GitHub
tests/                            testes automatizados
docs/                             esta documentação
data/                             criado na primeira execução (banco e logs)
```

## Coletores

Cada coletor é uma thread com seu próprio intervalo. Uma exceção em um ciclo é
registrada no log e o coletor segue no ciclo seguinte.

| Coletor | Intervalo padrão | O que faz |
|---|---|---|
| ping | 2 s (configurável) | Eco ICMP para o roteador e para cada servidor de teste. Alimenta a máquina de estados, os alertas e o histórico de latência. |
| tráfego | 2 s | Lê os contadores de bytes da interface ativa e calcula as taxas. |
| rede | 15 s | Rota padrão, interface, IP local, DNS do sistema, Wi-Fi; IP público a cada 10 min ou quando a rede muda. |
| dns | 30 s (configurável) | Tempo de resposta do DNS do sistema e dos resolvedores de referência. |
| serviços | 60 s (configurável) | Requisição HTTPS a cada serviço externo configurado. |
| rotina | 20 s | Consolida amostras por minuto, aplica a retenção (uma vez por hora), dispara o teste de velocidade automático e a busca de dispositivos agendada. |

O teste de velocidade e a busca de dispositivos rodam em threads próprias, uma de
cada vez, e nunca ao mesmo tempo que o outro.

Pausar o monitoramento (botão na barra lateral ou `POST /api/monitor`) suspende
os coletores sem encerrar o aplicativo. O intervalo pausado aparece como lacuna.

## Estado da conexão

`monitor/connectivity.py` é lógica pura, sem rede nem relógio próprio, o que
permite testá-la com cenários. A cada ciclo de ping ela recebe as respostas e
decide:

- **Online**: pelo menos um servidor externo respondeu e as métricas da janela
  (60 s por padrão) estão abaixo dos limites.
- **Instável**: há resposta, mas perda, latência ou jitter passaram do limite de
  atenção; ou o ciclo atual ficou sem resposta e ainda não caracteriza queda.
- **Offline**: N ciclos seguidos (3 por padrão) sem nenhuma resposta externa. A
  queda é datada a partir da primeira falha da sequência.

Regras complementares:

- se o ICMP não responde mas uma conexão TCP na porta 443 funciona, há internet
  (ICMP bloqueado) e não se registra queda;
- cada queda recebe um alcance: `link` (interface sem rede), `lan` (o roteador
  também não respondia), `wan` (o roteador respondia) ou `unknown`;
- um salto grande no relógio entre dois ciclos é tratado como pausa (computador em
  repouso), não como queda, seguido de 10 s de carência;
- um servidor que nunca responde enquanto os outros respondem é marcado como
  "sem resposta" e sai das médias;
- durante o teste de velocidade do próprio monitor os ciclos continuam detectando
  queda, mas não entram na janela de qualidade.

## Armazenamento

Arquivo único `data/netmon.db`, SQLite em modo WAL, com uma conexão de escrita e
uma de leitura. Horários em milissegundos desde a época Unix (UTC).

| Tabela | Conteúdo | Retenção |
|---|---|---|
| `ping_samples` | uma linha por sonda de ping | curta (48 h por padrão) |
| `ping_minute` | por alvo e minuto: enviados, recebidos, média, mínimo, máximo, jitter | longa (30 dias por padrão) |
| `dns_samples`, `http_samples` | cada verificação de DNS e de serviço | longa |
| `traffic_minute` | bytes recebidos e enviados por minuto | longa |
| `wifi_samples` | sinal, ruído, taxa e canal | longa |
| `speedtests` | cada teste, inclusive os que falharam | longa |
| `outages` | início, fim e alcance de cada queda | longa |
| `events` | linha do tempo (quedas, alertas, mudanças de rede) | longa |
| `devices` | inventário da rede local | até ser apagado |
| `settings`, `meta` | configurações e metadados | permanente |

Os gráficos leem amostras brutas para períodos de até 1 hora e os agregados por
minuto para períodos maiores, sempre reduzidos a blocos de tamanho fixo:

| Período | Tamanho do bloco |
|---|---|
| 15 min | 5 s |
| 1 h | 15 s |
| 24 h | 5 min |
| 7 dias | 30 min |
| 30 dias | 2 h |

Se o aplicativo for encerrado à força durante uma queda, ela fica aberta no
banco. Na abertura seguinte é fechada com o horário da última medição gravada e
anotada como "fim estimado": depois desse ponto não há dados, então não se
afirma que a queda continuou.

## API local

Todas as rotas respondem JSON em `http://127.0.0.1:8765`.

| Rota | Função |
|---|---|
| `GET /api/state` | retrato atual completo (conexão, alvos, rede, Wi-Fi, DNS, serviços, tráfego, alertas, teste em andamento) |
| `GET /api/stream` | fluxo de eventos (SSE) |
| `GET /api/live` | ciclos recentes de ping, para preencher os gráficos ao abrir a página |
| `GET /api/history?range=` | séries do período (`15m`, `1h`, `24h`, `7d`, `30d`) |
| `GET /api/outages`, `GET /api/events`, `DELETE /api/events` | quedas e linha do tempo |
| `GET /api/speedtests`, `DELETE /api/speedtests/{id}` | histórico de testes |
| `POST /api/speedtest/start`, `POST /api/speedtest/cancel` | teste manual |
| `GET /api/devices`, `POST /api/devices/scan`, `PUT`/`DELETE /api/devices/{id}` | inventário |
| `POST /api/oui/download` | baixa a base de fabricantes da IEEE |
| `GET /api/diagnostics?range=`, `POST /api/diagnostics/check` | diagnóstico e verificação imediata |
| `GET /api/report?range=`, `GET /api/export?kind=&range=` | resumo e CSV |
| `GET`/`PUT /api/settings`, `POST /api/settings/reset` | configurações |
| `POST /api/monitor` | pausar e retomar |
| `POST /api/notifications/test` | notificação de teste |
| `GET /api/logs`, `GET /api/system` | log recente e dados do aplicativo |
| `POST /api/shutdown` | encerrar |

### Tempo real

A interface abre uma única conexão `GET /api/stream` (Server-Sent Events). O
backend publica em um barramento em memória e cada aba recebe só o que mudou:
`tick` (resultado de cada ciclo de ping), `traffic`, `netinfo`, `dns`, `http`,
`speedtest` (progresso e resultado), `devices`, `event`, `settings` e `monitor`.
Se a conexão cai, o navegador reconecta sozinho e busca o estado de novo. Um
cliente lento perde mensagens antigas em vez de segurar os coletores.

## Segurança

O servidor escuta só em `127.0.0.1`, então não é alcançável por outros aparelhos
da rede. Além disso:

- o cabeçalho `Host` precisa ser local, o que impede que um site externo alcance
  a API apontando um nome de domínio para `127.0.0.1` (DNS rebinding);
- rotas que alteram algo exigem `Origin` local ou o cabeçalho
  `X-Requested-With: netmon`, e corpo em JSON de até 1 MB;
- a interface é servida com `Content-Security-Policy` restrita à própria origem,
  sem scripts embutidos nem recursos externos;
- os arquivos estáticos são servidos só de dentro de `web/`;
- valores de configuração são validados no backend antes de serem aplicados.
  Servidores de teste aceitam apenas nomes de host ou IPs válidos, e os comandos
  do sistema são chamados com lista de argumentos, nunca por shell.

## Ciclo de vida

1. `app.py` cria a pasta de dados, configura o log e tenta obter a trava
   `data/netmon.lock`. Se outra instância já está rodando com a mesma pasta de
   dados, apenas abre o navegador nela e sai.
2. Abre o banco, fecha quedas deixadas abertas, carrega as configurações.
3. Sobe o servidor HTTP na porta 8765. Se estiver ocupada, tenta as 20 seguintes.
4. Inicia os coletores e abre o navegador.
5. Ao receber `Ctrl+C`, `SIGTERM`, `SIGHUP` (janela do Terminal fechada),
   `Ctrl+Break` ou o fechamento da janela no Windows, ou `POST /api/shutdown`
   (botão da interface e `python -m netmon --stop`): para os coletores, cancela um teste de velocidade em
   andamento, fecha a queda aberta, grava os agregados pendentes, fecha o banco
   e libera a trava.

## Interface

Módulos ES carregados direto pelo navegador. `store.js` mantém o estado recebido
por SSE e avisa as páginas; cada página em `js/pages/` monta sua tela e cancela
suas assinaturas ao sair, sem recarregar o documento. Os gráficos são desenhados
em `<canvas>` por `charts.js`, com um só eixo vertical por gráfico, legenda,
dica ao passar o mouse e uma visão em tabela dos mesmos dados.

## Testes

`scripts/test.sh` (ou `scripts\test.bat` no Windows) roda tudo. Os testes usam
`unittest` e não acessam a internet. No GitHub Actions, a cada envio, rodam no
Windows (Python 3.9 e 3.13) e no macOS, junto com:

- `tests/smoke_app.py`: abre o monitor de verdade, espera as medições, faz a
  verificação imediata e a busca de dispositivos e encerra por sinal, conferindo
  código de saída, log e integridade do banco;
- `tests/ci_windows_scripts.py` (só Windows): roda os `.bat` numa pasta com
  espaços, parênteses e acentos, instala e remove o início automático e faz a
  cópia de segurança com o monitor rodando.

| Arquivo | O que verifica |
|---|---|
| `test_stats.py` | jitter, perda, percentis e nota de qualidade |
| `test_icmp.py` | checksum, montagem e leitura de pacotes, horário de chegada do kernel, ping real ao próprio computador (inclusive com o processo sobrecarregado) |
| `test_dns.py` | pacotes DNS e consulta a um resolvedor falso em `127.0.0.1` |
| `test_connectivity.py` | cenários da máquina de estados: queda, retorno, pausa, ICMP bloqueado, alcance |
| `test_engine.py` | fluxo de queda ponta a ponta, pausa e retomada, início e parada das threads |
| `test_alerts.py` | persistência mínima, intervalo entre repetições, tipos desligados |
| `test_storage.py` | gravação, agregação por minuto, séries, retenção, reabertura do banco |
| `test_config.py` | validação e recuperação de configurações inválidas |
| `test_speedtest.py` | motor contra um servidor local com banda limitada, cota, cancelamento, reserva, agendamento |
| `test_diagnostics.py` | cada regra com históricos montados para o caso |
| `test_parsers.py` | leitura das saídas de `route`, `ifconfig`, `scutil`, `netstat`, `arp`, `traceroute`, `networkQuality` |
| `test_server.py` | rotas, proteção de `Host` e `Origin`, limites de corpo, SSE, encerramento |
| `test_reports.py` | resumo do período e CSV |
| `test_bus_and_lock.py` | barramento e trava de instância única |
| `test_windows.py` | latência do Windows, escolha do adaptador, Wi-Fi, ARP em português e inglês, traceroute, notificação, `--stop`, cópia de segurança; no Windows também a API real (tamanho das estruturas, ping e traceroute no loopback, contadores, trava entre processos) |
| `js/fmt.test.mjs` | formatação de números e durações na interface (precisa de Node.js) |
