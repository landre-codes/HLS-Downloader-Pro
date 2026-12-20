# Avisos de terceiros / Third-party notices

O HLS Downloader Pro é distribuído sob a **GNU General Public License v3.0** (`GPL-3.0-only`, ver `LICENSE`).
Ele utiliza as bibliotecas abaixo, cada uma com sua própria licença.

## Bibliotecas embutidas no aplicativo

| Componente | Licença | Uso |
|---|---|---|
| **PySide6 / Shiboken6** | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only (metadados das wheels 6.12.0) | Bindings Python para o Qt |
| **Qt 6** | LGPLv3 / GPLv3 / comercial | Framework de UI |
| **requests** | Apache-2.0 | Raspagem HTML (fallback) |
| **beautifulsoup4** | MIT | Parsing HTML (fallback) |
| **Playwright** | Apache-2.0 | Fallback por navegador (driver Python/Node; **não** inclui navegadores — usa o navegador do sistema) |
| **greenlet** | MIT AND PSF-2.0 | Dependência do Playwright |
| **Node.js** (runtime embutido no driver do Playwright) | MIT | Executa o driver do Playwright |
| **Python** | PSF License | Runtime |
| **PyInstaller** | GPLv2 ou posterior com exceção de bootloader | O executável inclui o bootloader |

O Playwright é distribuído sob Apache-2.0 (texto em `LICENSES/Apache-2.0.txt`);
o pacote `playwright-core` embutido no driver mantém seus próprios avisos de
terceiros (`playwright/driver/package/ThirdPartyNotices.txt`). Nenhum
navegador Chromium é baixado ou redistribuído pelo aplicativo.

PySide6 e Qt são utilizados pelo aplicativo e incluídos nas distribuições
empacotadas. Cada release deve ser auditada quanto aos módulos Qt efetivamente
entregues, aos respectivos textos de licença e às obrigações aplicáveis da
GPLv3/LGPLv3 (inclusive substituição das bibliotecas, quando exigida).
A presença destes avisos, por si só, **não comprova** a conformidade do bundle.
A licença GPLv3 do aplicativo é compatível com as opções open-source
pertinentes de PySide6/Qt e com as licenças declaradas de yt-dlp (Unlicense),
requests (Apache-2.0), beautifulsoup4 (MIT), cryptography (Apache-2.0/BSD)
e blake3 (CC0/Apache-2.0), respeitadas as condições próprias de cada
componente.

Os pacotes Windows e Linux examinados incluem Qt Graphs, Qt Quick 3D e
Qt Virtual Keyboard. A documentação do Qt 6.12 lista esses módulos sob GPLv3
na edição open-source. Os textos da GPLv3 e da LGPLv3 acompanham a distribuição
em `LICENSE` e `LICENSES/LGPL-3.0.txt`. O SBOM identifica os arquivos do build.
A autoria e os termos dos componentes de terceiros incorporados em cada módulo
devem ser conferidos para a versão entregue. [Licenciamento do Qt 6.12](https://doc.qt.io/qt-6.12/licensing.html)

## Ferramentas obtidas em tempo de execução (não distribuídas)

Estas ferramentas **não são incluídas** no instalador. O aplicativo pode
baixá-las a pedido do usuário, na pasta de ferramentas do próprio app:

| Ferramenta | Licença | Observação |
|---|---|---|
| **yt-dlp** | Unlicense | Binário oficial baixado do GitHub |
| **ffmpeg / ffprobe** | GPLv3 ou LGPLv2.1+ (depende do build) | Builds do Gyan/johnvansickle/evermeet; o usuário escolhe instalar |
| **gallery-dl** | GPL-2.0-only | Instalado via pip (desenvolvimento) ou detectado no PATH |
| **you-get** | MIT | Instalado via pip (desenvolvimento) ou detectado no PATH |
| **get-sauce** | MIT | Binário oficial do GitHub com verificação SHA-256 |
| **svtplay-dl** | MIT | Instalado via pip (desenvolvimento) ou detectado no PATH |
| **aria2c** | GPL-2.0-or-later | Instalado pelo gerenciador de pacotes do sistema |
| **wget** | GPL-3.0-or-later | Instalado pelo gerenciador de pacotes do sistema |
| **puppeteer-core** (npm) | Apache-2.0 | Opcional, instalado na pasta de ferramentas do app via npm; requer Node.js (MIT) já instalado |

Caso você redistribua builds do ffmpeg junto com o aplicativo, as obrigações
da licença correspondente (GPL/LGPL) passam a se aplicar à sua distribuição.
Por isso o projeto mantém o download em tempo de execução.

## Ícones de navegadores

Os ícones dos navegadores são usados apenas para identificar a origem dos
cookies na interface:

Os traçados dos cinco glifos monocromáticos em `hlsdl/ui/icons/browsers/`
coincidem com os SVGs do Simple Icons 11.15.0. As cópias locais acrescentam
o preenchimento na cor da marca. A tabela registra a licença individual
quando informada pelo catálogo. Os titulares conservam os direitos sobre
as marcas. [Catálogo consultado](https://github.com/simple-icons/simple-icons/blob/11.15.0/_data/simple-icons.json) · [Aviso do Simple Icons](https://github.com/simple-icons/simple-icons/blob/11.15.0/DISCLAIMER.md)

| Arquivo | Autoria ou marca | Termos e origem |
|---|---|---|
| `brave.svg` | Brave Software | Licença individual não indicada no catálogo. [Recursos da marca](https://brave.com/brave-branding-assets) |
| `chrome.svg` | Google Chrome | Licença individual não indicada no catálogo. [Diretrizes do Chrome](https://partnermarketinghub.withgoogle.com/brands/chrome) |
| `firefox.svg` | Mozilla Firefox | Licença individual não indicada no catálogo. [Uso dos logotipos](https://mozilla.design/firefox/logos-usage/) |
| `opera.svg` | Opera | Licença individual não indicada no catálogo. [Diretrizes da Opera](https://brand.opera.com) |
| `vivaldi.svg` | Vivaldi Technologies | O catálogo atribui CC BY 4.0. [Licença](https://creativecommons.org/licenses/by/4.0/) · [Material de imprensa](https://vivaldi.com/press) |
| `chromium.svg` | The Chromium Authors | Traçados correspondentes ao arquivo do Commons, classificado como domínio público por simplicidade geométrica. [Arquivo e histórico](https://commons.wikimedia.org/wiki/File:Chromium_Logo.svg) |
| `edge.svg` | Microsoft Corporation | O SVG corresponde ao original do Commons salvo o fim de linha. Licença MIT, com aviso em `LICENSES/edge-MIT.txt`. [Arquivo e atribuição](https://commons.wikimedia.org/wiki/File:Microsoft_Edge_logo_(2019).svg) |

As bandeiras do seletor de idioma são desenhos SVG locais e simplificados,
usados apenas como apoio visual; o nome do idioma continua sendo a
identidade principal.

## Marcas

YouTube, Qt, FFmpeg e demais nomes são marcas de seus respectivos titulares.
Este projeto não é afiliado a nenhum deles.
