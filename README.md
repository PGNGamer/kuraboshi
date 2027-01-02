# Kuraboshi

A home storage server you install from a USB stick. It joins your drives so one can fail without losing files, shares them with the people you choose, watches how hot the drives get, and updates itself. Built on Ubuntu 24.04 LTS.

**Download the installer:** [latest release](https://github.com/PGNGamer/kuraboshi/releases/latest), the file ending in `-installer.iso`. When the repository is private, sign in to GitHub with an account that may see it.

**Status: early.** It passes a full install and update test in a virtual PC before every release. It hasn't been proven on real server hardware yet, so keep a second copy of anything that matters.

## Install it on a server

1. Write the installer to a USB stick (4 GB or bigger) with balenaEtcher or Rufus. This erases the stick.
2. Plug the server into your router with a cable, and start it from the stick. Turn Secure Boot off if the stick is refused.
3. Pick the small drive for the system, type ERASE, and choose the admin password and your time zone.
4. Take the stick out and restart. If it doesn't start, set the small drive first in the BIOS boot order.
5. Open the address on the server's screen from your PC or phone, and make the owner account with the setup code shown there.
6. On the Storage page, pick the drives for files. **This erases them.** Drives that already hold something, such as Windows, start out unticked. So does an M.2 drive beside a set of hard drives, because it is better used as fast space.

Kuraboshi takes over the whole computer: it has no desktop, and it replaces Windows if you pick the Windows drive.

After a reinstall, the Storage page offers to connect the earlier storage with its files. User accounts and the list of what was in the trash bin are on the system drive, so those start over.

## Use it from a Windows PC

The Windows app is for Windows 10 (version 1903 or newer) and 11. It puts Kuraboshi's drives in File Explorer and opens the server panel, at home and away.

1. On the server's page, open *Devices* and turn on network drives.
2. On the same page, download the Windows app on the PC and run it. The app isn't signed yet, so Windows may say it protected your PC: choose *More info*, then *Run anyway*.
3. At home, type the server's address, your name and your password.

**Away from home** uses [Tailscale](https://tailscale.com), so no port is opened on your router. On the *Devices* page turn on away from home and sign in to Tailscale. Then install Tailscale on the PC and sign in with the same account. Tailscale's free plan is for personal use. Server sign-ins run out after a while unless you turn off key expiry for the server on Tailscale's machines page.

How it is kept safe:

- **Each PC has its own key and its own drive password.** Remove it on the *Devices* page and both stop at once. Your own password isn't kept on the PC.
- **The app only talks to your server.** It keeps the server's certificate from the first connection and refuses any other.
- **Rights are the same everywhere.** View only is view only in File Explorer too, and people without *Can connect away from home* are refused from outside.
- **Deleted files go to the trash bin.** Saving over a file on a network drive doesn't keep the old one.

## Use it from Linux or a Mac

The same app, with your drives in a *Kuraboshi* folder in your home folder. The *Devices* page has the downloads and the steps for each.

- **Linux:** one file for any 64-bit PC. Allow it to run as a program, then open it. Connecting drives needs an administrator's password once. Some systems, such as Ubuntu 24.04, don't let unknown programs shut their pages in, so there the app runs without that extra protection. It shows only your own server, and every other address opens in your browser.
- **Mac:** for Intel and for Apple's chip. The app isn't signed by Apple yet, so the first time you allow it under *System Settings, Privacy & Security*.

## Plex and Hosting

Each is downloaded from its maker when you first turn it on, so the server needs the internet for that.

- **Plex:** the owner turns it on and pastes a code from [plex.tv/claim](https://www.plex.tv/claim). It sees the Plex drive as `/media/plex`, to look at only.
The *Hosting* page has all your servers in one place. *New server* asks first what kind it should be:

- **Minecraft:** real Java Edition servers, plain or with Fabric or NeoForge, from version 1.18.2 on. You accept Minecraft's EULA when you make one. Only players you let in can join. Worlds are backed up every day as zip files in the Game servers drive, and you can bring a world from another PC as a zip.
- **BeamMP:** for driving BeamNG.drive with friends. It needs a free key from the [BeamMP Keymaster](https://keymaster.beammp.com/), one for each server. The key is never shown again and stays out of backups. Add cars and maps as .zip files, which players download when they join, and server plugins as .zip or .lua. Backups are made on days something changed.
- **Websites, for the owner only:** simple websites you upload, WordPress, your own apps (Node, Python, a Dockerfile or a ready image) and Kuraboshi Cloud, under *Hosting*. Nobody else with an account sees this page. Every website starts private, for your home network and Tailscale. To publish one, connect Cloudflare on that page with an API token and pick an address on your own domain. No port is opened on your router. Each website runs in containers of its own, without your drives, and can't connect to the server or to anything at home. Backups of a website stay on this server. Kuraboshi Cloud copies its new files every night while it stays on, to the same drives.
- **Virtual machines:** virtual PCs for trying an operating system before it goes on a real one. They start from an .iso or .img in your drives, as old PCs (BIOS), new PCs (UEFI) or new PCs with Secure Boot. Once a system is installed, the machine starts from it, and *Start from the image* installs again. You use their screen in the browser, and checkpoints bring a machine back to how it was. Turn on SVM Mode (AMD) or Virtualization Technology (Intel) in the server's BIOS, or they are very slow.

**More pools:** the *Storage* page can make extra pools from unused drives, each with its own space and protection. Shared drives (what people see under *Files*) live on one pool each. Add your own, such as "Work", and move any of them from one pool to another. If a pool goes missing, only its own shared drives stop. The main storage always has to be there.

**A pool only for Kuraboshi Cloud:** tick *Only for Kuraboshi Cloud* when you make a pool, and nothing else can use it: no shared drive goes there, and its room doesn't count as room for files. New Kuraboshi Cloud websites keep their accounts, files and nightly copy on it. Move one that is there already under *Hosting*, its *Settings*, *Where its files are*. It is off while its files are copied, and a move that a power cut stopped goes on by itself. Without its pool it doesn't start, so it can't begin again with nothing.

**Fast space:** on the *Storage* page, a second drive, best an M.2, can hold game servers and machines, which run a lot quicker from it. Shared drives can live there too. Making it **erases that drive**. Everything on it is copied to the main storage every night, because one drive alone has no protection. If the drive dies, the last copy comes back with one button. You can also stop using it, and everything moves back. The server's own system drive can't be used for this.

Mods and virtual machines run programs from other people. Each game server and each machine runs under its own limited account and only sees its own folder, not your drives. They do share your network.

Players on your network or your Tailscale join with the address on the page. For anyone else, forward the port on your router: 25565 for the first Minecraft server, and 30814, both TCP and UDP, for the first BeamMP one.

## Updates

- **On GitHub:** every change to `main` builds a new version. It is installed in a virtual PC, used, updated and broken on purpose. Only if all of that works does it become a release.
- **On the server:** it looks for a new release at about 4 in the morning and installs it. Kuraboshi is away for under a minute, and it waits if files are being uploaded.
- **If a new version doesn't start:** the server goes back to the one that worked, and skips the broken one.
- **The apps** for phones and computers come with it. The server keeps the newest ones and hands them to people who are signed in, on the *Devices* page and when an app looks for a new version.
- **When the repository is private:** the server needs a key. The owner makes a fine-grained token on GitHub that may only read this repository's contents, and puts it in on the *Updates* page. It stays on the server, readable by root only, and is sent to GitHub and nowhere else. While the repository is public any key seems to work, so after making it private choose *Look for a new version* once, to be sure. Kuraboshi warns two weeks before the key runs out, and when GitHub stops taking it.
- **Before making it private:** update every phone and computer app once. Apps from before 0.17 ask GitHub themselves and find nothing there afterwards. One that was missed is installed again from the server, on the *Devices* page in a browser.
- **On the page:** *Updates* shows what is installed, installs right away, goes back a version, or turns the nightly updates off.
- **Ubuntu's security fixes** install by themselves. The Updates page says when one needs a restart.
- **Version numbers:** the first two are in the `VERSION` file, the last is the build number.

A server that is older than 0.17 can't use a key. Update it while the repository is public, or put `kuraboshi-update` from the newest release on it, log in on the server's own screen as `admin`, and run `sudo python3 kuraboshi-update key` (paste the key, then press Ctrl+D) and `sudo python3 kuraboshi-update now`.

Whoever controls the GitHub account controls what servers install, so protect it with two-step sign-in.

## Try it on a PC (practice mode)

On any computer that isn't an installed server, the four drives and their temperatures are made up and files stay in a `data` folder next to the code. `start.sh` does the same as `start.bat` on Linux or a Mac.

1. Install Python 3.10 or newer from https://www.python.org/downloads/ (tick "Add python.exe to PATH").
2. Double-click `start.bat`. The first start takes a minute and needs the internet.
3. Your browser opens http://127.0.0.1:8710. Make the owner account.

For game hosting, double-click `start-hosting.bat` instead. It opens http://127.0.0.1:8720.

To stop it, close the black window. To start over from nothing, delete the `data` folder.

## What works

| Part | What it does |
|---|---|
| Setup and sign-in | First visit makes the owner. Passwords are stored scrambled (scrypt). Five wrong tries lock that name for a minute. |
| Users | Owner and admins add users. A new user gets a one-time code and sets their own password. |
| Permission levels | Owner, admin, member, guest, with the same switches as the design. Only the owner changes them. |
| Drive access | None, View or Edit per drive, per user. Guests can only ever view. |
| Files | Browse, upload, download files or whole folders (as a zip file), new folder, delete. |
| Trash bin | Deleted files and replaced files go here. Restore never overwrites. Kept 7 to 90 days (starts at 30). Owner and admins can empty it. |
| Storage (installed server) | Joins the picked drives with ZFS: one drive can fail, mirrored pairs, two can fail, mirror, or none. Warns when a drive is lost. |
| Drives and heat | Each drive's temperature, health, serial and hours. M.2 drives have their own, higher limit. Records a warning 5° below the limit, and shuts the server down after two readings in a row at the limit (30 seconds apart). Drives that don't report a temperature are called out. Restart and shut down buttons. |

## What works in game hosting

In practice mode the game servers are pretend: nothing is downloaded or started, and the players are made up. Backups and mod files are real files.

| Part | What it does |
|---|---|
| Customers | The owner adds a customer, who gets a one-time code and sets their own password. Suspend stops their servers and keeps them stopped. |
| Servers | Pick a game, a size and a name. Each server gets its own port. The owner's are free; customers' show a monthly price. |
| Memory | Every server takes memory from the machine's total. A size that no longer fits can't be picked. |
| Console | Start, stop, restart, send commands, see and kick players. |
| Mods | For Minecraft with Fabric or NeoForge: add .jar files, switch them off and on, remove them, change kind and version (a backup is made first). |
| Backups | Back up now, download, restore (the current state is saved first), delete, and a daily automatic backup that keeps the last 3 to 14. |
| Owner pages | Memory left to sell, busiest servers, customers, and which of the 12 games are offered. |

Not built yet for game hosting: real game servers (they need Linux and containers), taking payment, customers signing up by themselves, the public website (domain, https), modpacks from a link, and adding games from the page.

## What is not built yet

- Replacing a failed drive from the page (for now it takes a command on the server's own screen)
- Messages to your phone when a drive has trouble. For now it is only shown on the page.
- Games other than Minecraft and BeamMP, and installing a whole modpack from a link
- Sharing by link and erase (their switches exist, marked "not built yet")

## What was tested

Installed in a virtual machine with a system drive and four storage drives, on old (BIOS) and new (UEFI) start-up: setup, storage, files, restart, shutdown, starting with a drive missing, reinstalling while keeping the files, updating, and recovering from a broken update. The virtual drives have no temperature sensors, so real temperatures through an LSI card are not tested yet.

The Linux app is used against the real server in the virtual machine before every release, and the Mac app on real Macs, with Intel and with Apple's chip, whenever it changes: connecting, real network drives, the panel, switching between two addresses, and updating.

The Windows app is installed and used on Windows Server 2022 and 2025 (the same base as Windows 10 and 11) before every release: connecting, drives, the panel, switching between two addresses, a different server, updating and uninstalling. The last step of away from home, with a real Tailscale account, can only be tried by you.

Minecraft is downloaded and started for real, plain, Fabric and NeoForge, up to the point where it asks for its EULA. A stand-in server tests everything after that. BeamMP is downloaded and run for real, with a made-up key, so joining with the game itself is not tested. Plex is installed for real, up to the account sign-in.

## For whoever works on the code

```
kuraboshi/
  core.py      the rules: accounts, levels, drives, files, trash bin, heat
  system.py    the machine underneath: pretend, or a real Linux server
  minecraft.py real game servers; mcfiles.py is where Minecraft's files come from, beammp.py is what is special about BeamMP
  machines.py  virtual machines
  sites.py     websites
  cloudflare.py  how visitors get to the public ones
  hosting.py   game hosting: games, servers, mods, backups, customers
  recipes.json the games on offer
  api.py       web requests in, core calls out
  web/         the page (plain HTML, CSS and JavaScript, no build step)
installer/
  build.sh          makes the USB image (on Ubuntu 24.04)
  package.sh        makes the update package
  kuraboshi-helper  what the page may ask the system to do, with full rights
  kuraboshi-update  the updater
  kuraboshi-remote  turns network drives, the way in from outside, Plex and machines on and off
  kuraboshi-check   finds out why the storage is slow; kuraboshi/check.py puts it in words
  kuraboshi-fast    extra pools, moving shared drives, and the fast space with its nightly copy
  kuraboshi-game    runs one game server, shut in; kuraboshi-machine does the same for a virtual machine, kuraboshi-site for a website
  files/            start-up, screen and installer programs
tests/         python -m pytest   (needs: pip install pytest httpx)
ci/vm-test.py  installs a finished image in a virtual PC and uses it
android/       the Android app (plain Java, no libraries); ci/android-test.py uses it on a virtual phone
windows/       the Windows app (C#), its installer, and tests/try_app.py which uses it on real Windows
```

Settings, as environment variables: `KURABOSHI_EDITION` (`storage` or `hosting`), `KURABOSHI_DATA` (where files and accounts live), `KURABOSHI_PORT` (8710), `KURABOSHI_HOST` (127.0.0.1).
