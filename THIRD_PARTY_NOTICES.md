# Avisos de terceiros / Third-party notices

O HLS Downloader Pro é distribuído sob a **GNU General Public License v3.0** (`GPL-3.0-only`, ver `LICENSE`).
Ele utiliza as bibliotecas abaixo, cada uma com sua própria licença.

## Bibliotecas embutidas no aplicativo

| Componente | Licença | Uso |
|---|---|---|
| **PySide6 / Qt for Python** | LGPLv3 (ou comercial) | Interface gráfica (Qt 6) |
| **Qt 6** | LGPLv3 / GPLv3 / comercial | Framework de UI |
| **requests** | Apache-2.0 | Raspagem HTML (fallback) |
| **beautifulsoup4** | MIT | Parsing HTML (fallback) |
| **Python** | PSF License | Runtime |
| **PyInstaller** (apenas build) | GPLv2 com exceção de bootloader | Empacotamento |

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

## Ferramentas obtidas em tempo de execução (não distribuídas)

Estas ferramentas **não são incluídas** no instalador. O aplicativo pode
baixá-las a pedido do usuário, na pasta de ferramentas do próprio app:

| Ferramenta | Licença | Observação |
|---|---|---|
| **yt-dlp** | Unlicense | Binário oficial baixado do GitHub |
| **ffmpeg / ffprobe** | GPLv3 ou LGPLv2.1+ (depende do build) | Builds do Gyan/johnvansickle/evermeet; o usuário escolhe instalar |

Caso você redistribua builds do ffmpeg junto com o aplicativo, as obrigações
da licença correspondente (GPL/LGPL) passam a se aplicar à sua distribuição.
Por isso o projeto mantém o download em tempo de execução.

## Ícones de navegadores

Os ícones dos navegadores são usados apenas para identificar a origem dos
cookies na interface:

- Chrome, Firefox, Opera, Vivaldi e Brave: glifos obtidos do projeto
  [Simple Icons](https://simpleicons.org/). A licença CC0 do repositório
  **não deve ser interpretada como autorização universal** para utilização
  dos logotipos individuais; verificar também as orientações dos titulares.
- Microsoft Edge e Chromium: arquivos atribuídos ao Wikimedia Commons.
  **Pendente:** documentar a URL da página de cada arquivo, a licença
  específica, o autor e as modificações feitas, quando houver.
- Antes da próxima publicação de binários, confirmar a proveniência e as
  condições de utilização de **cada um** dos sete SVGs da pasta
  `hlsdl/ui/icons/browsers/` e registrar os resultados aqui.
- As marcas e logotipos pertencem aos seus respectivos titulares. Os
  ícones servem somente para identificar navegadores; o projeto não é
  afiliado a seus fabricantes.

As bandeiras do seletor de idioma são desenhos SVG locais e simplificados,
usados apenas como apoio visual; o nome do idioma continua sendo a
identidade principal.

## Marcas

YouTube, Qt, FFmpeg e demais nomes são marcas de seus respectivos titulares.
Este projeto não é afiliado a nenhum deles.
