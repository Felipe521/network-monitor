# Funcionalidades

Como cada número é obtido, o que ele significa e quais são os limites da medição.
O texto descreve o macOS; o que muda no Windows está em [No Windows](#no-windows).

## Regra geral: nada é inventado

Todo valor exibido vem de uma medição feita neste computador. Quando a medição não pôde
ser feita, a interface mostra "indisponível", "sem dados" ou um traço, e diz o
motivo quando ele é conhecido. Não há valores de demonstração no aplicativo.

## Monitoramento contínuo

### Ping, latência, jitter e perda

A cada ciclo (2 s por padrão) o monitor envia um eco ICMP para o roteador e para
cada servidor de teste configurado (por padrão 1.1.1.1, 8.8.8.8 e 9.9.9.9).

- **Latência da internet** em um ciclo é a **mediana** das respostas dos
  servidores externos. Assim, um servidor lento sozinho não distorce o número.
- **Jitter** é a média das diferenças absolutas entre respostas consecutivas
  de um mesmo servidor; o painel mostra a média entre os servidores. Pares em
  que uma das sondas se perdeu não entram na conta.
- **Perda de pacotes** é, para cada servidor externo, a fração de sondas da
  janela que ficaram sem resposta; o painel mostra a média entre os servidores.
  Um servidor que nunca responde enquanto os outros respondem fica fora da
  conta, para não fabricar perda. A perda de cada servidor aparece separada na
  página de monitoramento.
- **Variação da latência** é a diferença entre a maior e a menor latência da
  janela.
- As métricas do painel usam uma **janela deslizante** de 60 s (configurável).

Em Wi-Fi, o rádio do Mac entra em economia de energia entre pacotes, e acordá-lo
soma alguns milissegundos a uma sonda isolada. Antes de cada medição o monitor
envia um eco de aquecimento ao roteador, que é descartado. O resultado se
aproxima do que um tráfego contínuo (chamada de vídeo, jogo) realmente enfrenta.

O instante de chegada de cada resposta é o registrado pelo kernel do macOS, não
o momento em que o programa consegue ler o pacote. Sem isso, a latência medida
subiria sempre que o próprio monitor estivesse ocupado (ao abrir, ao montar um
gráfico longo, durante um teste de velocidade). Na validação, com o processo
propositalmente sobrecarregado, o relógio do programa indicava de 77 a 227 ms
para destinos que respondiam em 3 a 17 ms; com o horário do kernel o valor
medido não se alterou.

Se o macOS não permitir o socket ICMP, o monitor usa o `/sbin/ping` do sistema.
Se a rede bloquear ICMP, uma conexão TCP na porta 443 confirma que há internet
e não se registra queda. Nesse caso a latência exibida é o tempo dessa conexão,
a interface avisa que a verificação está sendo feita por TCP e a perda aparece
como não mensurável.

### Estado: Online, Instável e Offline

- **Online**: há resposta e as métricas da janela estão dentro dos limites.
- **Instável**: há resposta, mas a perda, a latência média ou o jitter passou do
  limite de atenção. O painel mostra qual deles.
- **Offline**: 3 ciclos seguidos (configurável) sem resposta de nenhum servidor
  externo. Um pacote perdido isolado não é queda.

Cada queda guarda início, fim, duração e **alcance**:

| Alcance | Significado |
|---|---|
| Este Mac ficou sem rede | a interface ficou sem conexão (Wi-Fi desligado, cabo solto) |
| Rede local | o roteador também parou de responder |
| Depois do roteador | o roteador respondia, a internet não |
| Indeterminado | o roteador não estava sendo monitorado |

O **tempo conectado** conta desde o último retorno. Se não houve queda desde a
abertura, conta desde que o monitor foi aberto, e a interface diz isso: o monitor
não sabe há quanto tempo a conexão já estava de pé antes de ele começar a medir.

Quando o Mac dorme, não há medição. O intervalo aparece como lacuna nos gráficos
e como evento "Coleta retomada após pausa"; não é contado como queda.

### Nota de qualidade

Número de 0 a 100 calculado sobre a janela atual:

```
nota = 100 − perda − latência − jitter

perda:     0 ponto em 0 %      → 50 pontos a partir de 5 %
latência:  0 ponto até 30 ms   → 30 pontos a partir de 300 ms
jitter:    0 ponto até 5 ms    → 20 pontos a partir de 50 ms
```

Entre os extremos a penalidade cresce em linha reta. Faixas: 90 ou mais é
Excelente, 75 Boa, 50 Regular, 25 Ruim, abaixo disso Crítica. Sem dados
suficientes não há nota.

A perda pesa mais porque é o que mais prejudica chamadas, jogos e navegação. A
nota não considera a velocidade: um link lento e estável recebe nota alta.

### DNS

A cada 30 s o monitor envia consultas DNS diretas (UDP, sem cache do sistema) ao
DNS configurado no Mac e aos resolvedores de referência (Cloudflare e Google por
padrão), alternando entre nomes conhecidos. Registra tempo de resposta e falhas.
A comparação mostra se o DNS em uso é mais lento que as alternativas. Durante uma
queda o DNS não é medido: a falha seria só consequência da falta de internet.

### Serviços externos

A cada 60 s faz uma requisição HTTPS a cada serviço configurado (Google,
Cloudflare, Apple e GitHub por padrão) e registra se respondeu e em quanto tempo.
Serve para distinguir "a internet caiu" de "um site específico está fora".

### Informações da rede

Interface ativa e tipo (Wi-Fi ou cabo), IP local, máscara, roteador, DNS do
sistema e IP público (IPv4 e IPv6, com o ponto de presença da Cloudflare que
respondeu). O IP público é consultado a cada 10 minutos e quando a rede muda; uma
troca de IP vira evento na linha do tempo.

Em Wi-Fi: sinal (RSSI), ruído, relação sinal-ruído, canal, banda, largura,
padrão (Wi-Fi 5, 6, 7), taxa do enlace e segurança. O **nome da rede** exige
permissão de Localização do macOS e aparece como indisponível.

### Tráfego

Taxa de download e upload da interface ativa, lida dos contadores do sistema a
cada 2 s. É o tráfego deste Mac, não o da rede toda, e não é um teste de
velocidade: mostra o que está sendo usado no momento.

## Teste de velocidade

Mede a banda com transferências reais. Não há resultado estimado: se o teste não
pôde ser feito, ele é gravado como falha, com o motivo, e sem números.

### Motor principal: Cloudflare

Usa `speed.cloudflare.com`, o mesmo serviço do site de teste da Cloudflare.

1. **Latência e jitter**: uma série de requisições mínimas ao servidor.
2. **Download**: 4 conexões paralelas (configurável) por 6 s (configurável).
3. **Upload**: o mesmo, enviando dados.

O primeiro 1,5 s de cada fase é descartado (a conexão ainda está acelerando). A
velocidade é o volume transferido no restante dividido pelo tempo. A interface
mostra a curva em tempo real e o resultado guarda servidor, data e bytes
transferidos. A curva do upload começa meio segundo depois do início: antes
disso os bytes contados estão enchendo os buffers de envio do sistema, não o
link, e o monitor prefere não mostrar um número que sabe estar errado. Se uma fase for interrompida antes de 2,5 s de medição estável,
o teste é dado como falho em vez de registrar um número pouco confiável.

Cada fase tem um teto de 500 MB. A Cloudflare limita cerca de 1 GB de download
por hora por endereço IP; ao atingir a cota ela recusa novas transferências. O
monitor guarda o prazo informado por ela (mesmo se for fechado e reaberto), não
tenta a Cloudflare de novo antes disso e avisa na página de Velocidade quanto
falta para liberar.

### Motor de reserva: networkQuality da Apple

Quando a Cloudflare recusa por cota ou está inacessível, o monitor usa o
`networkQuality`, que vem com o macOS. O resultado registra que veio do motor de
reserva e por quê. Diferenças:

- não mede jitter;
- só entrega o resultado no fim, depois de 20 a 30 s. Para o teste não parecer
  parado, o número e a curva ao vivo vêm dos contadores de bytes da interface
  deste Mac enquanto o `networkQuality` roda. É uma medição real, mas do que
  passa pela interface (inclui cabeçalhos de protocolo e qualquer outro tráfego
  do Mac), por isso costuma ficar um pouco acima do resultado final, que é
  sempre o informado pela Apple. A página identifica a origem da curva;
- a Apple escolhe o servidor, que pode ficar em outro país, o que eleva o ping
  daquele teste.

O motor preferido é escolhido em Configurações. Se ele falhar, o outro é usado e
isso fica registrado no resultado.

### Durante o teste

O monitoramento continua detectando quedas, mas as amostras de latência do
período não entram na nota de qualidade, nos alertas nem no diagnóstico: a
latência sobe porque o próprio teste está enchendo o link. Essa latência sob
carga é guardada com o resultado do teste, exibida na página Velocidade e usada
para avaliar o roteador (ver *Diagnóstico*).

### Teste automático e consumo de dados

O teste automático roda a cada 12 horas por padrão. O primeiro acontece pouco
depois da abertura, se o último teste gravado for mais antigo que o intervalo.
Depois de uma falha, tenta de novo em 15 minutos. Não roda com a conexão offline
nem com o monitoramento pausado.

Um teste precisa encher o link para medi-lo, então consome mais quanto mais
rápida for a conexão. Em um link de cerca de 470 Mbps, cada teste transferiu de
0,6 a 0,7 GB pelo motor da Cloudflare e cerca de 1 GB pelo da Apple. A página
Velocidade mostra o total transferido pelos testes do período e quanto o último
usou. Em conexões com franquia, desligue o teste automático.

### Plano contratado

Informando as velocidades contratadas, cada resultado é comparado a elas. O
mínimo aceitável é 80 % por padrão. Por Wi-Fi, um resultado abaixo do plano não
prova nada sobre o link: o diagnóstico pede a repetição por cabo antes de
qualquer conclusão.

## Dispositivos conectados

A busca faz três coisas e só elas:

1. envia um ping para cada endereço da sub-rede deste Mac;
2. lê a tabela ARP do sistema, que associa IP e endereço MAC;
3. pergunta o nome de cada IP ao DNS do roteador e por mDNS (Bonjour).

Não abre conexões com os aparelhos, não testa portas e não lê nada deles.

Para cada aparelho: nome (quando ele se anuncia), IP, MAC, fabricante, situação
(online ou visto pela última vez em tal horário) e quando foi visto pela primeira
vez. Você pode dar um nome próprio a cada aparelho e esquecer os que não existem
mais. O nome fica guardado só neste Mac.

O **fabricante** vem dos três primeiros bytes do MAC, consultados na base pública
da IEEE. Ela só é baixada quando você clica no botão correspondente (alguns
megabytes, de `standards-oui.ieee.org`). Endereços MAC aleatórios, usados por
celulares e computadores recentes em Wi-Fi, são identificados como "endereço
privado" e não revelam o fabricante.

A busca roda ao abrir o monitor e quando você clica em atualizar. Uma busca
periódica pode ser ligada em Configurações.

## Histórico e relatórios

Períodos de 15 minutos, 1 hora, 24 horas, 7 dias e 30 dias, com gráficos de:

- latência (média e faixa mínimo-máximo) do roteador e da internet;
- perda de pacotes e jitter;
- velocidade de download e upload dos testes;
- disponibilidade, quantidade e duração das quedas;
- tempo de resposta do DNS e dos serviços;
- tráfego e sinal do Wi-Fi.

Cada gráfico tem dica ao passar o mouse e uma visão em tabela com os mesmos
números. Lacunas (Mac dormindo, monitor fechado ou pausado) aparecem como
interrupções na linha, não como zero.

A **disponibilidade** é a fração dos ciclos medidos em que pelo menos um servidor
externo respondeu. Períodos sem medição não contam nem a favor nem contra; o
relatório informa quanto do período foi de fato monitorado.

**Exportação** em CSV (separador ponto e vírgula, vírgula decimal, pronto para o
Excel e o Numbers em português): latência, testes de velocidade, quedas, eventos,
DNS e serviços. **Imprimir relatório** gera uma versão do período em tema claro,
que pode ser salva em PDF pelo diálogo de impressão.

## Diagnóstico

Analisa o histórico do período escolhido e lista o que encontrou. Cada item traz:

- o que foi detectado e qual indicador foi afetado;
- quando aconteceu (com os horários dos episódios);
- onde o sintoma aparece;
- causas possíveis e sugestões de correção.

### Onde o sintoma aparece

O monitor mede dois trechos: deste Mac até o roteador, e do roteador até a
internet. Comparando os dois, cada achado é classificado:

| Local | Critério |
|---|---|
| Rede local | o sintoma já aparece no trecho até o roteador |
| Depois do roteador | o roteador responde bem e só os servidores externos pioram |
| Serviço ou rota específica | só um destino é afetado |
| DNS | a conectividade funciona, a tradução de nomes falha ou demora |
| Indeterminado | os dados não permitem separar os trechos |

"Depois do roteador" inclui modem, cabeamento externo, a rede da operadora e a
própria internet. Medindo de um único computador não dá para separar esses itens,
e o diagnóstico diz isso em vez de apontar a operadora. Quando o resultado
justifica procurar a operadora, a sugestão orienta a levar o relatório exportado,
com horários e medições, e a repetir o teste por cabo antes.

### O que é verificado

- **Quedas**: quantidade, duração, alcance predominante e concentração em algum
  horário do dia.
- **Latência alta**: minutos acima do limite, comparados com o roteador.
- **Perda de pacotes**: frequência e trecho em que aparece.
- **Jitter**: oscilação sustentada.
- **Um único servidor ruim**: latência ou perda só para um destino é relatada
  como informação, não como problema da conexão.
- **Rede local irregular**: resposta do roteador lenta ou com perda.
- **DNS**: lentidão, falhas e existência de resolvedor mais rápido.
- **Serviços**: falha em um só (provável problema do serviço) ou em vários.
- **Velocidade**: abaixo do plano, e grande variação entre testes.
- **Latência sob carga**: se a latência sobe muito durante o teste de velocidade,
  o roteador está enfileirando demais (bufferbloat).
- **Wi-Fi**: sinal fraco ou relação sinal-ruído baixa no período.

O cartão **Verificações do período** lista tudo o que foi examinado, com o
número medido, inclusive o que estava normal. Assim fica claro o que o
diagnóstico olhou e o que ele não tinha dados para avaliar.

### Verificação imediata

O botão **Verificar agora** faz, na hora: uma rajada de pings ao roteador e aos
servidores, consultas DNS, acesso aos serviços e um `traceroute` até um servidor
externo, mostrando em que salto a latência aumenta. Útil no meio de um problema.

## Alertas

Tipos: queda, retorno da conexão, latência alta, perda de pacotes, jitter alto,
DNS lento ou falhando e velocidade abaixo do plano. Cada um pode ser desligado.

Para não incomodar:

- um alerta só dispara se o problema **persistir** (20 s por padrão);
- o mesmo tipo não se repete antes do **intervalo mínimo** (10 min por padrão);
- o aviso de retorno sempre é enviado, com a duração da queda;
- depois de uma queda, os alertas de latência, perda e jitter esperam a janela de
  métricas se renovar;
- medições feitas durante o teste de velocidade do próprio monitor não geram alerta.

Os alertas aparecem na interface, na linha do tempo e como notificação do macOS.
A notificação é enviada pelo `osascript` e aparece em nome do "Editor de Scripts".
Se ela não aparecer, confira em Ajustes do Sistema › Notificações se o Editor de
Scripts está permitido. Há um botão de teste em Configurações.

## Configurações

| Grupo | Opções |
|---|---|
| Monitoramento | iniciar medindo ao abrir, intervalo e tempo limite do ping, janela das métricas, monitorar o roteador, servidores de teste |
| DNS e serviços | intervalos, nomes consultados, resolvedores de referência, serviços verificados |
| Limites | latência (atenção e crítico), jitter, perda (atenção e crítico), DNS, falhas seguidas para considerar offline |
| Teste de velocidade | motor, teste automático e frequência, duração, conexões paralelas, plano contratado, mínimo aceitável |
| Alertas | ligar ou desligar, notificações do macOS, som, persistência mínima, intervalo entre repetições, tipos |
| Histórico | retenção das amostras detalhadas (48 h) e do histórico (30 dias) |
| Aparência | tema escuro ou claro |
| Dispositivos | buscar ao abrir, busca periódica |
| Aplicativo | versão, endereço local, pasta de dados, tamanho do banco, log recente, restaurar padrões, encerrar |

Valores fora da faixa são recusados com uma mensagem que explica o limite. As
mudanças valem na hora, sem reiniciar. **Restaurar os valores padrão** desfaz os
ajustes sem apagar o histórico.

## O que o monitor acessa na internet

| Destino | Para quê | Quando |
|---|---|---|
| 1.1.1.1, 8.8.8.8, 9.9.9.9 | ping | a cada ciclo |
| DNS do sistema, 1.1.1.1, 8.8.8.8 | consultas DNS | a cada 30 s |
| google.com, cloudflare.com, apple.com, github.com | verificação HTTPS | a cada 60 s |
| one.one.one.one | consulta do IP público | a cada 10 min |
| speed.cloudflare.com | teste de velocidade | manual ou a cada 12 h |
| servidores da Apple (`networkQuality`) | teste de velocidade de reserva | quando a Cloudflare recusa |
| standards-oui.ieee.org | base de fabricantes | só quando você pede |

Servidores, nomes e serviços podem ser trocados em Configurações. Nenhum dado
seu é enviado: são sondas de medição, e o histórico fica só neste Mac.

## Observações técnicas

- Ao lado de `data/netmon.db` ficam `netmon.db-wal` e `netmon.db-shm`. São parte
  do banco (o SQLite do macOS os mantém mesmo depois de fechar) e devem ser
  copiados ou apagados junto com ele. `scripts/backup.sh` gera um arquivo único.
- Só uma instância roda por pasta de dados. Abrir o iniciador de novo apenas
  mostra a interface da que já está rodando.
- Se a porta 8765 estiver ocupada, o monitor usa a próxima livre e informa o
  endereço na janela do Terminal.

## No Windows

As medições, os cálculos, o histórico e a interface são os mesmos. Muda só a
forma de ler o sistema: no Windows tudo vem da API do próprio sistema (pelo
`ctypes` do Python), sem ler saída de comandos, que muda com o idioma do Windows,
e sem privilégios de administrador.

| Medição | Como é feita no Windows |
|---|---|
| Ping e traceroute | `IcmpSendEcho` (biblioteca `iphlpapi`). Cada destino tem sua própria chamada, em paralelo. |
| Rota, adaptador, IP, máscara, DNS | `GetBestRoute` e `GetAdaptersAddresses`: o adaptador é o que tem a rota para a internet. |
| Tráfego | contadores de 64 bits do adaptador (`GetIfEntry2`). |
| Wi-Fi | serviço WLAN do Windows (`wlanapi`): nome da rede, sinal, canal, banda, padrão, taxa e segurança. |
| Dispositivos | ping na sub-rede e tabela ARP (`arp -a`, entendida em português ou em inglês). |
| Notificações | aviso do Windows criado pelo PowerShell. O texto vai por variável de ambiente, nunca dentro do comando. |

Diferenças que aparecem na tela:

- **Latência**: o Windows informa o tempo do ping em milissegundos inteiros (3 ms
  quer dizer entre 3 e 4 ms). O monitor mede a mesma sonda com o relógio de alta
  resolução do processo e usa esse valor **só dentro do intervalo informado
  pelo Windows**: o atraso do próprio programa nunca aumenta a latência além do
  que o sistema mediu, e o valor nunca fica abaixo dele.
- **Wi-Fi**: o Windows não informa ruído (e, portanto, a relação sinal-ruído)
  nem a largura do canal; esses campos aparecem como indisponíveis. A banda vem
  da frequência informada pelo adaptador; só pelo número do canal ela não é
  deduzida a partir do Wi-Fi 6E, porque os mesmos números existem em 2,4 e
  6 GHz. A partir do Windows 11 24H2, nome da rede, sinal e canal exigem a
  permissão de Localização para aplicativos da área de trabalho; sem ela o
  Windows recusa a leitura e a interface diz isso.
- **Teste de velocidade**: o `networkQuality` é do macOS, então o único motor é
  a Cloudflare. Com a cota esgotada, o teste é gravado como falha com o tempo
  que falta, sem número e sem motor alternativo fingindo resultado.
- **Encerramento**: `Ctrl+C`, `Ctrl+Break`, fechar a janela, sair da conta ou
  desligar o Windows encerram as coletas, fecham a queda em andamento e gravam o
  banco. O Windows dá poucos segundos ao programa ao fechar a janela; o
  encerramento normal leva menos de um.
- **Início automático**: um atalho na pasta Inicializar do usuário abre o monitor
  com o `pythonw` (sem janela), sem tarefa agendada nem registro do sistema.

