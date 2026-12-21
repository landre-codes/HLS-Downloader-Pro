# Aviso de privacidade — HLS Downloader Pro

**Versão 1.2 — 20/12/2026**

Este aviso explica quais dados o HLS Downloader Pro trata, onde ficam e o que
sai do seu computador. Em resumo: **o aplicativo não tem telemetria, não
possui conta de usuário e não envia dados de uso ao desenvolvedor**. Tudo o
que você configura ou baixa fica armazenado localmente.

## 1. Dados armazenados no seu computador

- **Configurações (`settings.ini`)**: tema, idioma, pasta de saída,
  concorrência, limite de velocidade, motor de download, comando
  personalizado (se houver), opções de compressão, canal do yt-dlp e se os
  cookies estão habilitados — quando habilitados, guardamos apenas o nome do
  navegador escolhido ou o **caminho** do arquivo `cookies.txt`, nunca o
  conteúdo dos cookies.
- **Fila e histórico**: itens da fila e estado de downloads (`queue.json`) e o
  catálogo local (`catalog.sqlite3`) com caminhos, hashes e metadados das
  mídias processadas.
- **Sidecars de integridade**: arquivos `*.hlsdl.json` opcionais ao lado das
  mídias baixadas/convertidas, com tamanho, hash, duração e configurações. A
  URL de origem é gravada sem tokens de query string.
- **Logs**: registros rotativos na pasta de configuração do app. Tokens de
  URLs assinadas, cabeçalhos `Authorization`/`Cookie` e caminhos de arquivos de
  cookies são **redigidos** antes de chegar ao log.
- **Miniaturas e temporários**: miniaturas ficam em pasta temporária e são
  apagadas ao encerrar o aplicativo; pastas de trabalho ocultas criadas por
  motores externos são removidas ao fim de cada download.
- **Backups de compressão**: originais arquivados em `HLS-Backups`, quando
  você escolhe manter o original.

Você controla esses dados: em **Configurações → Privacidade e dados** é
possível escolher o **nível de log** (Normal, Detalhado ou Somente avisos e
erros) e usar **Limpar dados locais** para remover seletivamente logs,
miniaturas temporárias, catálogo local, histórico da fila (itens finalizados e
`queue.json`), sidecars de integridade na pasta de saída e avisos de
recuperação. A limpeza é bloqueada enquanto há downloads ou compressão em
andamento; os arquivos de mídia baixados por você não são apagados.
Configurações, logs, catálogo, sidecars e a pasta de miniaturas também podem
ser apagados manualmente a qualquer momento, ou desinstalando o aplicativo.

## 2. Conexões de rede

O aplicativo só se conecta à rede quando necessário para a sua solicitação:

- **Download/compressão**: conexões HTTP(S) diretamente aos sites, CDNs e
  URLs que você informa, com TLS validado e a política de rede do app (por
  exemplo, páginas públicas não são autorizadas a redirecionar nem apontar
  recursos para loopback/rede local).
- **Instalação/atualização de ferramentas**: quando você pede, o app baixa
  ferramentas das fontes oficiais (GitHub Releases, PyPI, npm ou gerenciador
  de pacotes do sistema). `yt-dlp` e `get-sauce` têm download verificado por
  SHA-256; atualizações do app usam manifesto assinado com Ed25519.
- **Verificação de atualizações**: só ocorre quando você clica em
  **Verificar atualizações** na aba Sobre; nesse momento o app consulta a API
  pública de releases do GitHub, como qualquer requisição HTTP (IP e
  User-Agent são visíveis ao GitHub).
- **Nenhuma telemetria**: o app não envia estatísticas de uso, histórico,
  URLs baixadas nem identificadores para o desenvolvedor.

## 3. Cabeçalhos, cookies e navegador

- O `User-Agent` identifica o aplicativo/sistema para o site acessado.
- O cabeçalho `Referer` só é enviado quando o destino tem a **mesma origem**
  da página, sem query string, fragmento ou credenciais, e é descartado em
  redirecionamentos para outros hosts.
- Cookies só são usados se você habilitar a opção e apontar um arquivo
  `cookies.txt` ou escolher um navegador instalado; eles são aplicados às
  ferramentas de download e apenas aos domínios compatíveis. Cookies do
  navegador são lidos somente pelas ferramentas externas (`yt-dlp`/`gallery-dl`)
  a partir do perfil escolhido; o arquivo `cookies.txt` permanece no seu
  computador e não é copiado pelo app.
- **Fallback por navegador** (`Playwright`/`puppeteer-core`): usa um navegador
  Chromium já instalado no sistema, em modo headless, com **contexto limpo e
  efêmero** — sem o seu perfil, histórico ou cookies do navegador. Requisições
  para hosts locais/privados são bloqueadas quando a página de origem é
  pública. Por padrão, domínios/padrões conhecidos de anúncios, popunders e
  rastreadores são bloqueados e popups são fechados; esse bloqueio pode ser
  desligado em Configurações → Privacidade e dados, onde também há o **Modo
  leve** opcional (bloqueia imagens, fontes e CSS no fallback). O bloqueio
  atua somente nesse navegador isolado do fallback, não no seu navegador
  pessoal nem em anúncios servidos pela mesma origem da página.
- Links abertos por botões (repositório, issues, página da release) são
  abertos no seu navegador padrão, sujeitos à política desse navegador.

## 4. Compartilhamento com terceiros

O aplicativo não vende nem compartilha dados com o desenvolvedor. Ao usar a
rede, os **próprios destinos acessados** (sites de download, GitHub, PyPI,
npm, gerenciador de pacotes, seu navegador) recebem as requisições
necessárias, conforme as políticas de privacidade deles. Não há anúncios,
analytics ou rastreadores embutidos.

## 5. Segurança e criptografia

- Todo tráfego do aplicativo usa HTTPS com validação de certificado; não há
  opção de desativar a verificação TLS.
- O aplicativo **não faz criptografia própria** dos arquivos locais de
  configuração, catálogo, logs ou sidecars. Eles ficam protegidos pelas
  permissões do seu usuário no sistema operacional; para proteção em repouso,
  recomendamos criptografia de disco do sistema (BitLocker, FileVault, LUKS)
  e restringir o acesso ao seu arquivo `cookies.txt`.
- Senhas e tokens não são armazenados pelo app; o `cookies.txt` é um arquivo
  seu e deve ser mantido em local seguro.

## 6. Seus direitos (LGPD, GDPR e similares)

Como os dados ficam no seu próprio computador e não são transmitidos ao
desenvolvedor, o exercício de direitos de acesso, correção e exclusão se dá
diretamente nos arquivos locais descritos acima (ou desinstalando o app). Para
dúvidas, use a página de issues do repositório:
<https://github.com/landre-codes/HLS-Downloader-Pro/issues>.

## 7. Alterações

Este aviso pode ser atualizado junto com o aplicativo. Mudanças relevantes
serão registradas no `CHANGELOG.md` e exigirão novo aceite no app. A versão
aceita fica registrada em `settings.ini`.
