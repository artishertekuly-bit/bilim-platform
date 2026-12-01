# Contabo VPS қорғанысы (2026-12-01)

Серверде қолмен жасалған өзгерістердің тізімі — қайта құрғанда немесе тексергенде осыны қолдан.
Бұл файлда IP, пароль, кілт жоқ: олар тек серверде және жергілікті `.bat` файлдарында.

## SSH
- `/etc/ssh/sshd_config.d/00-hardening.conf` (00 — cloud-init-тің `50-*.conf` файлынан бұрын оқылады, сондықтан осы мәндер жеңеді):
  `PasswordAuthentication no`, `KbdInteractiveAuthentication no`, `PermitRootLogin prohibit-password`,
  `X11Forwarding no`, `MaxAuthTries 3`.
- Тексеру: `sshd -T | grep -Ei 'passwordauthentication|permitrootlogin'`.
- Кіру тек кілтпен. Root паролі Contabo VNC консолі үшін сақталды.

## fail2ban
- `/etc/fail2ban/jail.d/sshd.local`: `backend = systemd`, `maxretry = 5`, `findtime = 10m`, `bantime = 1h`,
  `bantime.increment = true`, `bantime.maxtime = 1w`.
- Тексеру: `fail2ban-client status sshd`.

## Firewall (ufw)
- Әдепкі: кіріс — deny, шығыс — allow, routed — deny.
- Ашық: `22/tcp`, `80/tcp`, `443/tcp`, `443/udp` (v4 + v6) және Docker желілері `172.16.0.0/12`, `10.0.0.0/8`.
- Swarm порттары (`2377`, `7946`, `4789`) сырттан жабық — бір түйінді swarm-ға олар сырттан керек емес.
- ufw Docker жариялаған порттарды сүзбейді (DNAT → FORWARD), сондықтан Dokploy үшін төмендегі ереже бар.

## Dokploy (:3000) — тек SSH-туннель арқылы
- `/usr/local/sbin/bilim-block-dokploy.sh` `DOCKER-USER` тізбегіне (iptables + ip6tables) ереже қосады:
  `-i eth0 -p tcp -m conntrack --ctorigdstport 3000 --ctdir ORIGINAL -j DROP`. Скрипт идемпотентті.
- `bilim-dokploy-block.service` (`After=docker.service`, enabled) ережені әр жүктелгенде қайта қояды.
- Loopback арқылы кіру жұмыс істейді: Windows-та `contabo_dokploy.bat` →
  `ssh -N -L 127.0.0.1:3000:127.0.0.1:3000 root@<server>` → браузерде `http://127.0.0.1:3000`.
- Апаттық қайтару: `/usr/local/sbin/bilim-fw-rollback.sh` (ufw өшіреді, DOCKER-USER ережесін және unit-ті алады).

## Жаңартулар
- `unattended-upgrades` қосулы (күн сайын security). 2026-12-01 күні 9 security пакеті қолмен орнатылды
  (`unattended-upgrade -v`), reboot керек болмады.

## Бэкаптар
- `/opt/backups/bilim_vector` — `700 root`, файлдар — `600 root` (өзгеріс керек болмады).
