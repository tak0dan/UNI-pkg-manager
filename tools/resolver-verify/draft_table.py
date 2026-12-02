# Draft of the curated table. Every name here is checked against real metadata by collect_metadata.py
# before it is shipped. Columns: pacman aur apt dnf zypper flatpak snap nix brew cask winget scoop choco
# "=" means "same as the program key". "" means: not claimed (unknown or not offered).
COLS = "pacman aur apt dnf zypper flatpak snap nix brew cask winget scoop choco".split()
# key, home domain(s) that prove it is the program, row
ROWS = r"""
firefox|firefox.com mozilla.org|= || = | = |MozillaFirefox|org.mozilla.firefox| = | = || = |Mozilla.Firefox| = |Firefox
thunderbird|thunderbird.net mozilla.org|=||=|=|MozillaThunderbird|org.mozilla.thunderbird|=|=||=|Mozilla.Thunderbird|=|=
chromium|chromium.org|=||=|=|=|org.chromium.Chromium|=|=||=||=|=
google-chrome|google.com/chrome google.com chrome.com||=||||com.google.Chrome||=||=|Google.Chrome|googlechrome|GoogleChrome
brave|brave.com||brave-bin||||com.brave.Browser|=|=||brave-browser|Brave.Brave|=|=
vlc|videolan.org|=||=|=|=|org.videolan.VLC|=|=||=|VideoLAN.VLC|=|=
mpv|mpv.io|=||=|=|=|io.mpv.Mpv||=|=||mpv.net-no|=|mpvio
gimp|gimp.org|=||=|=|=|org.gimp.GIMP|=|=||=|GIMP.GIMP.3|=|=
inkscape|inkscape.org|=||=|=|=|org.inkscape.Inkscape|=|=||=|Inkscape.Inkscape|=|InkScape
blender|blender.org|=||=|=|=|org.blender.Blender|=|=||=|BlenderFoundation.Blender|=|=
krita|krita.org|=||=|=|=|org.kde.krita|=|=||=|KDE.Krita|=|=
kdenlive|kdenlive.org kde.org|=||=|=|=|org.kde.kdenlive|=|kdePackages.kdenlive||=|KDE.Kdenlive|=|=
obs-studio|obsproject.com obsproject|=||=|=|=|com.obsproject.Studio|=|=||obs|OBSProject.OBSStudio|=|=
audacity|audacityteam.org|=||=|=|=|org.audacityteam.Audacity|=|=||=|Audacity.Audacity|=|=
handbrake|handbrake.fr|=||=||handbrake-gtk|fr.handbrake.ghb||=||handbrake-app|HandBrake.HandBrake|=|=
libreoffice|libreoffice.org|libreoffice-fresh||=|=|=|org.libreoffice.LibreOffice|=|||=|TheDocumentFoundation.LibreOffice|=|libreoffice-fresh
vscode|code.visualstudio.com visualstudio.com||visual-studio-code-bin|code|code||com.visualstudio.code|code|=||visual-studio-code|Microsoft.VisualStudioCode|=|=
code-oss|github.com/microsoft/vscode|code||||||||||||
vscodium|vscodium.com github.com/vscodium||vscodium-bin||||com.vscodium.codium|codium|=||=|VSCodium.VSCodium|=|=
sublime-text|sublimetext.com||sublime-text-4||||com.sublimehq.SublimeText|=|sublime4||=|SublimeHQ.SublimeText.4|=|sublimetext4
neovim|neovim.io|=||=|=|=|io.neovim.nvim|nvim|=|=||Neovim.Neovim|=|=
vim|vim.org|=||=|vim-enhanced|=|org.vim.Vim||=|=||vim.vim|=|=
emacs|gnu.org/software/emacs gnu.org|=||=|=|=|org.gnu.emacs|=|=|=||GNU.Emacs|=|Emacs
git|git-scm.com|=||=|=|=|||=|=||Git.Git|=|=
github-cli|cli.github.com github.com/cli|=||gh|gh|gh||gh|gh|gh||GitHub.cli|gh|gh
lazygit|github.com/jesseduffield|=||=||=|||=|=||JesseDuffield.lazygit|=|=
htop|htop.dev|=||=|=|=||=|=|=||||
btop|github.com/aristocratos|=||=|=|=||=|=|=||aristocratos.btop4win||
fd|github.com/sharkdp/fd|=||fd-find|fd-find|=|||=|=||sharkdp.fd|=|=
ripgrep|github.com/burntsushi|=||=|=|=|||=|=||BurntSushi.ripgrep.MSVC|=|=
bat|github.com/sharkdp/bat|=||=|=|=|||=|=||sharkdp.bat|=|Bat
fzf|github.com/junegunn|=||=|=|=|||=|=||junegunn.fzf|=|=
eza|github.com/eza-community eza.rocks|=||=||=|||=|=||eza-community.eza|=|=
git-delta|github.com/dandavison|=||=|=|=|||delta|=||dandavison.delta|delta|delta
go-yq|github.com/mikefarah mikefarah.gitbook.io|=|||yq||| yq |yq-go|yq||MikeFarah.yq|yq|yq
yq-python|github.com/kislyuk|yq||yq||||||python-yq||||
jq|jqlang jqlang.org stedolan.github.io|=||=|=|=||=|=|=||jqlang.jq|=|=
tmux|github.com/tmux|=||=|=|=|||=|=||||
curl|curl.se|=||=|=|=||=|=|=||cURL.cURL|=|=
wget|gnu.org/software/wget gnu.org|=||=|wget2-wget|=|||=|=||GNU.Wget2-no|=|Wget
nodejs|nodejs.org|=||=|=|nodejs-default||node|=|node||OpenJS.NodeJS|=|=
go|go.dev golang.org|=||golang-go|golang|=||=|=|=||GoLang.Go|=|golang
rustup|rustup.rs github.com/rust-lang rust-lang.org|=||=|=|=||=|=|=||Rustlang.Rustup|=|rustup.install
cmake|cmake.org|=||=|=|=||=|=|=||Kitware.CMake|=|=
ffmpeg|ffmpeg.org|=||=|ffmpeg-free-no|=||=|=|=||Gyan.FFmpeg|=|=
imagemagick|imagemagick.org|=||=|ImageMagick|ImageMagick||=|=|=||ImageMagick.ImageMagick|=|=
discord|discord.com discordapp.com|=||||=|com.discordapp.Discord|=|=||=|Discord.Discord|=|=
telegram|telegram.org desktop.telegram.org|telegram-desktop||telegram-desktop|telegram-desktop|telegram-desktop|org.telegram.desktop|telegram-desktop|telegram-desktop||telegram-desktop|Telegram.TelegramDesktop|telegram|telegram
signal|signal.org|signal-desktop|||||org.signal.Signal|signal-desktop|signal-desktop||signal|OpenWhisperSystems.Signal|signal|signal
slack|slack.com||slack-desktop||||com.slack.Slack|=|=||=|SlackTechnologies.Slack|=|=
zoom|zoom.us zoom.com||=||||us.zoom.Zoom|zoom-client|zoom-us||=|Zoom.Zoom|=|=
spotify|spotify.com||=||||com.spotify.Client|=|=||=|Spotify.Spotify|=|=
steam|steampowered.com|=||steam-installer|steam|=|com.valvesoftware.Steam|=|=||=|Valve.Steam|=|=
lutris|lutris.net|=||=|=|=|net.lutris.Lutris||=|||||
keepassxc|keepassxc.org|=||=|=|=|org.keepassxc.KeePassXC|=|=||=|KeePassXCTeam.KeePassXC|=|=
bitwarden|bitwarden.com|=|||||com.bitwarden.desktop|=|bitwarden-desktop||=|Bitwarden.Bitwarden|=|=
obsidian|obsidian.md|=|||||md.obsidian.Obsidian|=|=||=|Obsidian.Obsidian|=|=
filezilla|filezilla-project.org|=||=|=|=|org.filezillaproject.Filezilla|=|=|||||=
qbittorrent|qbittorrent.org|=||=|=|=|org.qbittorrent.qBittorrent||=||=|qBittorrent.qBittorrent|=|=
transmission|transmissionbt.com|transmission-gtk||transmission-gtk|transmission-gtk|transmission-gtk|com.transmissionbt.Transmission|=|transmission_4-gtk||=|Transmission.Transmission|=|=
wireshark|wireshark.org|wireshark-qt||=|=|wireshark|org.wireshark.Wireshark|=|=||wireshark-app|WiresharkFoundation.Wireshark|=|=
virtualbox|virtualbox.org|=||virtualbox|||||=||=|Oracle.VirtualBox||=
7zip|7-zip.org|=||=|7zip|7zip|||_7zz|sevenzip||7zip.7zip|=|=
starship|starship.rs|=||=||=||=|=|=||Starship.Starship|=|=
zsh|zsh.org sourceforge.net/projects/zsh|=||=|=|=|||=|=||||
fish|fishshell.com|=||=|=|=|||=|=||||
kitty|sw.kovidgoyal.net github.com/kovidgoyal|=||=|=|=|||=||=|||
alacritty|alacritty.org github.com/alacritty|=||=|=|=||=|=||=|Alacritty.Alacritty|=|=
godot|godotengine.org|=|||=|=|org.godotengine.Godot||godot_4||=|GodotEngine.GodotEngine|=|=
postman|postman.com getpostman.com||postman-bin||||com.getpostman.Postman|=|=||=|Postman.Postman|=|=
dbeaver|dbeaver.io|=|||||io.dbeaver.DBeaverCommunity|dbeaver-ce|dbeaver-bin||dbeaver-community|DBeaver.DBeaver.Community|=|=
element|element.io|element-desktop|||element-desktop|element-desktop|im.riot.Riot|element-desktop|element-desktop||=|Element.Element||element-desktop
syncthing|syncthing.net|=||=|=|=||=|=|=||Syncthing.Syncthing|=|=
"""
def rows():
    for line in ROWS.strip().splitlines():
        parts = [p.strip() for p in line.split("|")]
        key, home = parts[0], parts[1].split()
        cells = parts[2:]
        cells += [""] * (len(COLS) - len(cells))
        row = {c: (key if v == "=" else v) for c, v in zip(COLS, cells) if v and not v.endswith("-no")}
        yield key, home, row, len(parts) - 2
