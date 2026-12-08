# Network Monitor

Monitor de rede para macOS que roda inteiro no seu computador. Ele mede a conexão
continuamente (latência, jitter, perda de pacotes, quedas, DNS, serviços externos,
tráfego e Wi-Fi), faz testes de velocidade reais, guarda o histórico em um banco
local e explica, com base nesses dados, o que está acontecendo com a rede.

Tudo o que aparece na tela foi medido neste Mac. Quando uma informação não pode
ser obtida, a interface diz "indisponível" em vez de mostrar um valor.

## Como baixar

Pelo Terminal, com o `git` (vem com as Ferramentas de Linha de Comando da Apple):

```bash
git clone https://github.com/Felipe521/network-monitor.git ~/network-monitor
```

A pasta `network-monitor` fica na sua pasta pessoal. Abra-a no Finder e siga
os passos abaixo.

Também dá para baixar o ZIP pelo botão **Code › Download ZIP** na página do
projeto. Nesse caso o macOS marca os arquivos como vindos da internet e, no
primeiro clique duplo, pode dizer que não consegue verificar o desenvolvedor.
Para liberar, abra **Ajustes do Sistema › Privacidade e Segurança** e clique em
**Abrir Mesmo Assim** ao lado do aviso sobre o arquivo.

## Como abrir

1. No Finder, dê dois cliques em **`Iniciar Network Monitor.command`**.
2. Uma janela do Terminal abre, o monitor inicia e a interface aparece no
   navegador em `http://127.0.0.1:8765`.
3. As medições começam sozinhas. Não há cadastro, instalação nem senha.

Para encerrar: pressione `Ctrl+C` na janela do Terminal, feche essa janela, ou use
**Configurações › Aplicativo › Encerrar o monitor**. Nos três casos as coletas
param, uma queda em andamento é fechada no histórico e o banco é gravado.

Fechar só a aba do navegador não encerra o monitor: ele continua medindo e
guardando o histórico. Abra `http://127.0.0.1:8765` de novo quando quiser.

### Requisitos

- macOS (desenvolvido e validado no macOS 26.5 em um MacBook com Apple Silicon).
- Python 3.9 ou mais novo. O `/usr/bin/python3` das Ferramentas de Linha de
  Comando da Apple serve. Se ele não existir, o iniciador oferece abrir o
  instalador da Apple (`xcode-select --install`).
- Nenhuma biblioteca extra: o backend usa só a biblioteca padrão do Python e a
  interface não depende de CDN nem de etapa de compilação.

### Se o macOS disser que o arquivo não pode ser aberto

Isso acontece quando a pasta foi copiada de um jeito que removeu a permissão de
execução. No Terminal, dentro da pasta do projeto:

```bash
chmod +x "Iniciar Network Monitor.command" scripts/*.sh
```

Também dá para iniciar direto pelo Terminal:

```bash
python3 -m netmon
```

Opções: `--port 9000` (outra porta), `--no-browser` (não abre o navegador),
`--data-dir CAMINHO` (outra pasta de dados), `--verbose` (log detalhado) e
`--check` (faz uma medição única no Terminal e sai, útil para conferir se as
sondas funcionam).

## O que tem em cada página

| Página | Para quê |
|---|---|
| **Dashboard** | Estado da conexão agora (Online, Instável ou Offline), nota de qualidade, caminho Mac → roteador → internet com a latência de cada trecho, métricas ao vivo, IPs, DNS, disponibilidade e eventos recentes. |
| **Velocidade da internet** | Teste manual de download e upload com curva em tempo real, último resultado, histórico e comparação com o plano contratado. |
| **Monitoramento em tempo real** | Latência por servidor, DNS, serviços externos, tráfego da interface e dados do Wi-Fi, com pausa e janela de 1 a 15 minutos. |
| **Dispositivos conectados** | Inventário dos aparelhos visíveis na rede local: nome, IP, MAC, fabricante e situação. |
| **Histórico e relatórios** | Gráficos de 15 minutos a 30 dias, tabela de quedas, eventos, exportação em CSV e versão para impressão. |
| **Diagnóstico** | Problemas encontrados no período, com o que foi medido, quando, causas possíveis e o que fazer. Inclui uma verificação imediata com traceroute. |
| **Configurações** | Intervalos, servidores de teste, limites de alerta, teste automático, notificações, retenção e tema. |

A descrição completa de cada medição está em
[docs/FUNCIONALIDADES.md](docs/FUNCIONALIDADES.md) e a organização do código em
[docs/ARQUITETURA.md](docs/ARQUITETURA.md).

## Onde ficam os dados

Tudo fica na pasta `data/`, criada na primeira execução dentro da pasta do projeto:

- `data/netmon.db`: banco SQLite com medições, testes, quedas, eventos,
  dispositivos e configurações;
- `data/logs/netmon.log`: registro de funcionamento (até 6 arquivos de 1 MB);
- `data/oui.tsv`: base de fabricantes, só se você pedir para baixá-la.

Nada é enviado para fora. O monitor só fala com a internet para medir: pings,
consultas DNS, verificações HTTPS dos serviços configurados, consulta do IP
público e os testes de velocidade.

Para guardar uma cópia do histórico sem fechar o monitor:

```bash
scripts/backup.sh
```

Para começar do zero, feche o monitor e apague a pasta `data/`.

## Consumo de internet

- **Monitoramento contínuo**: da ordem de 50 MB por dia com as configurações
  padrão (estimativa pelo tamanho dos pacotes: pings a cada 2 s, DNS a cada 30 s
  e quatro verificações HTTPS por minuto).
- **Teste de velocidade**: um teste precisa encher o link para medi-lo, então o
  consumo cresce com a velocidade. Neste Mac, com cerca de 470 Mbps de download,
  cada teste transferiu de 0,6 a 0,7 GB pelo motor da Cloudflare e cerca de 1 GB
  pelo motor de reserva da Apple. Por isso o teste automático roda só a cada
  12 horas por padrão; a frequência pode ser mudada ou desligada em
  Configurações. A página Velocidade mostra quanto os testes já consumiram.

Se a sua conexão tem franquia de dados (4G/5G, por exemplo), desligue o teste
automático.

## Iniciar junto com o Mac (opcional)

```bash
scripts/instalar-inicio-automatico.sh
```

Cria um agente de inicialização só para o seu usuário, sem pedir senha. O monitor
passa a rodar em segundo plano a cada login, sem abrir o navegador. Para desfazer:

```bash
scripts/remover-inicio-automatico.sh
```

Observação: o macOS costuma impedir programas em segundo plano de ler pastas em
Documentos, Mesa e Downloads. Se usar o início automático, mantenha a pasta do
projeto em outro lugar (por exemplo, `~/Aplicativos/network-monitor`).

## Testes

```bash
scripts/test.sh
```

Roda 277 testes do backend e, se houver Node.js, 8 testes de formatação da
interface. Não precisam de internet: o que depende de rede usa servidores criados
pelos próprios testes em `127.0.0.1`. Detalhes em
[docs/ARQUITETURA.md](docs/ARQUITETURA.md#testes).

## Como atualizar

Se você baixou com `git clone`: encerre o monitor e, dentro da pasta do projeto,
rode `git pull`. A pasta `data/` não é afetada.

Se baixou o ZIP:

1. Encerre o monitor.
2. Substitua as pastas `netmon/`, `web/`, `scripts/`, `tests/`, `docs/` e os
   arquivos da raiz pela versão nova. **Não apague a pasta `data/`**.
3. Abra o monitor de novo.

O banco e as configurações são reaproveitados: tabelas novas são criadas na
abertura, e uma configuração que deixou de existir ou ficou inválida volta ao
valor padrão sem impedir o aplicativo de abrir. Antes de atualizar, vale rodar
`scripts/backup.sh`.

## Limitações conhecidas

- **Nome da rede Wi-Fi**: o macOS só revela o SSID a aplicativos com permissão de
  Localização, que um script Python não tem como pedir. Sinal, ruído, canal,
  banda e taxa do enlace aparecem normalmente; o nome aparece como indisponível.
- **Fabricante dos dispositivos**: depende da base pública da IEEE, baixada só
  quando você clica no botão da página Dispositivos. Celulares e computadores
  recentes usam endereço MAC aleatório em Wi-Fi e não têm fabricante identificável.
- **Dispositivos**: só aparecem aparelhos da mesma sub-rede deste Mac que
  respondem a ping ou constam na tabela ARP. Redes de convidados e aparelhos
  isolados pelo roteador ficam de fora.
- **Tráfego**: é o que passa pela interface deste Mac, não o consumo da casa.
- **Teste de velocidade pela Cloudflare**: há uma cota de cerca de 1 GB de
  download por hora por endereço IP. Atingida a cota, o monitor usa o
  `networkQuality` da Apple até ela liberar, avisa isso na página antes do teste
  e registra no resultado. O motor da Apple não mede jitter, e às vezes escolhe
  um servidor fora do país, o que aumenta o ping daquele teste.
- **Origem dos problemas**: o monitor compara o roteador com a internet para
  dizer se um sintoma aparece na rede local ou depois dela. "Depois do roteador"
  inclui modem, cabeamento externo, operadora e a própria internet; com medições
  feitas de um único computador não dá para separar esses trechos, e o
  diagnóstico não afirma que a culpa é da operadora.
- **Notificações**: aparecem em nome do "Editor de Scripts", porque são enviadas
  pelo `osascript` do sistema.
- **Mac em repouso**: enquanto o Mac dorme não há medição. O intervalo aparece
  como lacuna nos gráficos e não é contado como queda.
