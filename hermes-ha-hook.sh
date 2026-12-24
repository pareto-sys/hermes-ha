#!/bin/bash
# Hookscript Proxmox des deux conteneurs Hermes (principal et secours) : local:snippets/hermes-ha-hook.sh
# Avant le demarrage, refuse si l'autre conteneur a la main ou si l'adresse de service repond deja.
# Les deux conteneurs ont la meme adresse IP et la meme adresse MAC : ils ne doivent jamais tourner ensemble.
vmid=$1; phase=$2
[ "$phase" = pre-start ] || exit 0
export PATH=/usr/sbin:/usr/bin:/sbin:/bin LANG=C
. /etc/hermes-ha.conf 2>/dev/null || { echo "hermes-ha-hook : /etc/hermes-ha.conf illisible, demarrage autorise" >&2; exit 0; }
actif=$(cat /etc/pve/hermes-ha/actif 2>/dev/null | tr -cd '0-9')
dit() { echo "hermes-ha-hook : $*" >&2; echo "$(date -u '+%F %T') [$(hostname)] hook CT$vmid : $*" >> /var/log/hermes-ha.log; }

if [ "$vmid" = "$SECOURS_ID" ] && [ -e /run/hermes-ha/essai ] && pct config "$vmid" | grep -q '^net0:.*link_down=1'; then
  dit "essai sans reseau : demarrage autorise"; exit 0
fi
if [ -z "$actif" ]; then
  # fichier absent : le principal demarre, le secours non
  [ "$vmid" = "$PRINCIPAL_ID" ] && exit 0
  dit "REFUS : /etc/pve/hermes-ha/actif absent, le secours ne demarre pas"; exit 1
fi
if [ "$actif" != "$vmid" ]; then
  dit "REFUS : CT$actif a la main (voir 'hermes-ha etat' ; changer de cote = 'hermes-ha bascule' ou 'hermes-ha retour')"; exit 1
fi
ip neigh flush to "$IP_SERVICE" dev "$PONT" 2>/dev/null
ping -c 2 -W 1 -I "$PONT" "$IP_SERVICE" >/dev/null 2>&1
if ip neigh show to "$IP_SERVICE" dev "$PONT" 2>/dev/null | grep -q lladdr; then
  dit "REFUS : $IP_SERVICE repond deja sur $PONT (un autre conteneur Hermes tourne)"; exit 1
fi
exit 0
