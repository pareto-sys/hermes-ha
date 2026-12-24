# hermes-ha

Haute disponibilité **principal + secours** pour un conteneur Proxmox (LXC), **sans stockage partagé ni ZFS** :
copie périodique du disque, bascule automatique, protections contre le double démarrage, supervision Zabbix.

Écrit pour [Hermes Agent](https://hermes-agent.nousresearch.com/docs) (un assistant IA dont deux instances ne
doivent jamais tourner ensemble). La sonde HTTP est réglable : l'outil convient à tout service à état local.

> **English summary** — Active/passive failover for a Proxmox LXC container on local LVM-thin storage (no shared
> storage, no ZFS replication). A cold twin container on another node is kept in sync by LVM snapshot + rsync; a
> watchdog on the standby node promotes it automatically, with quorum-based fencing. Documentation and messages
> are in French.

| | Principal | Secours |
|---|---|---|
| Conteneur (exemple) | CT101 | CT201, restauré depuis une sauvegarde du principal |
| Nœud (exemple) | `pve-a` | `pve-b` |
| Adresse | `10.0.10.50` | la même, et la même adresse MAC |
| État normal | en marche | **éteint** |

## Pourquoi ce schéma

- **Un seul actif à la fois.** Hermes garde ses conversations dans une base SQLite locale, et Telegram ou Discord
  n'acceptent qu'une connexion par bot : deux instances actives se voleraient les messages.
- **Pas la HA native de Proxmox** : elle demande un stockage partagé ou du ZFS répliqué. Ici les nœuds sont en
  LVM local.
- **Même adresse pour les deux conteneurs** : rien à changer dans le reverse proxy, le pare-feu ni la supervision
  au moment de la bascule. En contrepartie, les deux conteneurs ne doivent **jamais** tourner ensemble : trois
  protections plus bas.

## Prérequis

- Un cluster Proxmox VE d'**au moins 3 nœuds** (ou 2 nœuds + un QDevice). La bascule exige le quorum : dans un
  cluster de 2 nœuds, la perte du principal fait perdre le quorum au secours, qui refuse alors de démarrer.
- Le disque du principal sur **LVM-thin**, en ext4 (instantané à chaud, comme `vzdump`).
- SSH par clé, en root, du nœud du secours vers le nœud du principal (c'est le cas entre nœuds d'un cluster).
- `rsync` et `curl` sur les deux nœuds, `curl` dans le conteneur.
- Le nom d'hôte de chaque nœud (`hostname`) égal à son nom dans la configuration.
- Zabbix est facultatif.

## Fonctionnement

Un seul outil, `/usr/local/sbin/hermes-ha`, installé sur les deux nœuds avec la même configuration
`/etc/hermes-ha.conf`.

| Mécanisme | Où | Rôle |
|---|---|---|
| `hermes-ha.timer` (chaque minute) | nœud du secours | **Surveillance** : interroge `http://IP_SERVICE:PORT/api/status` |
| `hermes-ha.timer` (chaque minute) | nœud du principal | **Garde** : arrête le principal s'il tourne alors que le secours a la main |
| `hermes-ha-synchro.timer` (à :10 et :40) | nœud du secours | **Copie** du disque du principal vers le secours (instantané LVM + `rsync`) |
| `/etc/pve/hermes-ha/actif` | cluster | Dit **qui a le droit de tourner** (l'identifiant du conteneur) |
| `local:snippets/hermes-ha-hook.sh` | les deux conteneurs | Refuse le démarrage de celui qui n'a pas la main |

### La bascule automatique

1. `SEUIL_ALERTE` minutes sans réponse (2 par défaut) : état 1, alerte « le principal ne répond plus ».
2. `SEUIL_BASCULE` échecs de suite (5 par défaut) : la surveillance interroge le nœud du
   principal.
   - **Nœud joignable** (service planté, conteneur arrêté) : bascule **propre**. Le principal est arrêté, son
     disque est recopié une dernière fois, le secours démarre. Aucune perte.
   - **Nœud mort** (plus de SSH, plus de ping sur ses deux adresses, hors ligne pour corosync, plus de réponse
     ARP) : bascule **d'urgence**. Le secours démarre sur la dernière copie : au pire 30 minutes perdues.
   - **Nœud injoignable mais pas mort** : pas de bascule, état 3, alerte « action manuelle requise ». C'est
     voulu : démarrer le secours alors que le principal tourne peut-être encore ferait deux instances.
   - Le service répond en local mais plus par le réseau : la bascule propre attend deux fois le seuil.
   - Le nœud du principal vient de redémarrer (moins de 10 minutes) : attente, le conteneur est en train de démarrer.
3. Le secours actif : état 2, alerte « bascule faite ».

**Le retour n'est jamais automatique** : on revient quand la panne est comprise, par `hermes-ha retour`.
Après une bascule ratée, plus de nouvel essai automatique pendant 6 heures.

### Les trois protections contre le double démarrage

1. `/etc/pve/hermes-ha/actif` est dans pmxcfs : il ne s'écrit **qu'avec le quorum**. Un nœud isolé ne peut pas
   se donner la main.
2. Le hookscript refuse le démarrage si `actif` désigne l'autre conteneur, ou si l'adresse de service répond déjà
   en ARP. Il joue aussi au démarrage du nœud (`onboot`) et pour un démarrage à la main dans l'interface.
3. La garde du nœud du principal arrête le principal dans la minute s'il tourne alors que le secours a la main.

## Commandes (sur le nœud du secours)

```bash
hermes-ha etat            # qui a la main, état, dernière copie, réponse du principal
hermes-ha bascule         # bascule voulue vers le secours, sans perte (avant d'éteindre le nœud du principal)
hermes-ha retour          # retour vers le principal, sans perte (copie inverse)
hermes-ha pause 60        # suspend la bascule automatique 60 min (maintenance du service)
hermes-ha reprise         # lève la pause, et le blocage posé après une bascule ratée
hermes-ha essai           # démarre le secours SANS réseau, contrôle le service, l'arrête, le recopie
hermes-ha synchro         # copie immédiate
tail -f /var/log/hermes-ha.log
```

Une bascule ou un retour coupe le service quelques minutes. **Ne pas démarrer les conteneurs à la main** : le
hookscript refusera celui qui n'a pas la main.

### Éteindre le nœud du principal (maintenance)

```bash
hermes-ha bascule         # le service passe sur le secours, sans perte
# ... arrêt, travaux, redémarrage du nœud : le principal ne démarre pas (le hookscript le refuse) ...
hermes-ha retour          # le service revient sur le principal avec tout ce qui s'est passé entre-temps
```

Sans la première commande, la bascule d'urgence se fait seule quelques minutes après l'arrêt.

### Après une bascule d'urgence

Le disque du principal est en retard sur celui du secours. `hermes-ha retour` l'écrase avec l'état du secours,
après avoir gardé un instantané LVM de sûreté (`ha-avant-retour-<id>`, supprimé seul au bout de 7 jours).

## Installation

Exemple : principal CT101 sur `pve-a`, secours CT201 sur `pve-b`.

1. Sur **les deux** nœuds :

   ```bash
   install -m 755 hermes-ha /usr/local/sbin/hermes-ha
   install -m 644 hermes-ha.conf.example /etc/hermes-ha.conf        # puis l'adapter, identique des deux côtés
   install -m 755 hermes-ha-hook.sh /var/lib/vz/snippets/hermes-ha-hook.sh
   install -m 644 hermes-ha.service hermes-ha.timer hermes-ha-synchro.service hermes-ha-synchro.timer /etc/systemd/system/
   install -m 644 hermes-ha.logrotate /etc/logrotate.d/hermes-ha
   systemctl daemon-reload
   ```

   Le stockage `local` doit accepter le type de contenu `snippets` (Datacenter → Storage → `local` → Content) :
   c'est là que Proxmox cherche les hookscripts.

2. Créer le secours sur `pve-b` en restaurant une sauvegarde du principal, avec **le même `net0`** (adresse IP et
   adresse MAC comprises) :

   ```bash
   pct restore 201 <stockage>:backup/<sauvegarde de CT101> --storage <stockage local de pve-b>
   pct config 201 | grep ^net0        # doit être identique à celui de CT101, hwaddr compris
   ```

   Si le pare-feu Proxmox est actif sur le conteneur, recopier `/etc/pve/firewall/101.fw` vers `201.fw` (la
   restauration ne le reprend pas) et y autoriser le nœud du secours vers `PORT` : c'est lui qui sonde.

3. Donner la main au principal, puis poser le hookscript :

   ```bash
   mkdir -p /etc/pve/hermes-ha && echo 101 > /etc/pve/hermes-ha/actif
   pct set 101 --hookscript local:snippets/hermes-ha-hook.sh        # sur pve-a
   pct set 201 --hookscript local:snippets/hermes-ha-hook.sh        # sur pve-b
   ```

4. Activer les minuteries :

   ```bash
   systemctl enable --now hermes-ha.timer hermes-ha-synchro.timer   # sur pve-b (secours)
   systemctl enable --now hermes-ha.timer                           # sur pve-a (principal)
   ```

5. Exclure le secours des sauvegardes planifiées (`exclude` du job) : c'est une copie, et un verrou de sauvegarde
   empêcherait son démarrage.

6. Vérifier : `hermes-ha synchro`, `hermes-ha essai`, puis `hermes-ha etat`.

## Réglages (`/etc/hermes-ha.conf`)

| Variable | Rôle |
|---|---|
| `PRINCIPAL_ID`, `SECOURS_ID` | identifiants des deux conteneurs |
| `PRINCIPAL_NOEUD`, `SECOURS_NOEUD` | noms des nœuds (`hostname`) |
| `PRINCIPAL_SSH`, `SECOURS_SSH` | adresses des nœuds sur le réseau du cluster |
| `PRINCIPAL_ADMIN` | seconde adresse du nœud du principal (second ping avant de le déclarer mort) |
| `IP_SERVICE`, `PORT` | adresse et port du service, identiques pour les deux conteneurs |
| `PONT` | pont Proxmox qui porte l'adresse de service (contrôle ARP) |
| `SEUIL_ALERTE`, `SEUIL_BASCULE` | minutes sans réponse avant l'alerte, puis avant la bascule |
| `SONDE_CHEMIN` | facultatif — chemin HTTP interrogé (défaut `/api/status`) |
| `SONDE_MOTIF` | facultatif — expression `grep -E` attendue dans la réponse (défaut `"gateway_running": ?true`) ; vide = le code 200 suffit |
| `SONDE_MOTIF_ESSAI` | facultatif — idem pendant `essai`, où le service démarre sans réseau (défaut `"version"`) |
| `SERVICE` | facultatif — unité systemd affichée par `essai` (défaut `hermes-gateway`) |

Pour un autre service qu'Hermes : régler `PORT`, `SONDE_CHEMIN`, `SONDE_MOTIF`, `SONDE_MOTIF_ESSAI` et `SERVICE`.

## Supervision Zabbix (facultatif)

`zabbix-hermes-ha.py` crée les éléments et les déclencheurs (idempotent). Les éléments lisent, par l'agent de
chaque nœud, les fichiers de `/var/lib/hermes-ha/` : `etat`, `message`, `battement`, `derniere-synchro-ok`.

```bash
# secrets.json : {"api_url": "https://zabbix.example.org/api_jsonrpc.php", "token": "..."}  (droits 600)
ZBX_SECRETS=/chemin/secrets.json ZBX_HOTE_SECOURS=pve-b ZBX_HOTE_PRINCIPAL=pve-a python3 zabbix-hermes-ha.py
ZBX_SECRETS=/chemin/secrets.json ZBX_HOTE_SECOURS=pve-b ZBX_HOTE_PRINCIPAL=pve-a python3 zabbix-hermes-ha.py --etat
```

| État | Sens | Déclencheur | Gravité |
|---|---|---|---|
| 0 | principal OK | — | — |
| 1 | principal muet | Hermes : le principal ne répond plus (bascule automatique imminente) | Haute |
| 2 | secours actif | Hermes : bascule faite, le secours est actif | Haute |
| 3 | bascule bloquée | Hermes : bascule automatique bloquée, action manuelle requise | Désastre |
| 4 | secours actif mais muet | Hermes : le secours est actif mais ne répond pas | Désastre |
| 5 | pause | Hermes HA : bascule automatique en pause | Information |

S'y ajoutent : surveillance muette depuis 5 min (Haute), aucune copie réussie depuis 2 h (Moyenne), garde muette
sur le nœud du principal (Avertissement). L'envoi des alertes reste celui de vos actions Zabbix.

Sans Zabbix, les mêmes fichiers se lisent par n'importe quel outil : `etat` contient le code, `message` la phrase.

## Essais

| Essai | Commande | Attendu |
|---|---|---|
| Le secours démarre | `hermes-ha essai` | « ESSAI OK », le principal n'est pas touché |
| Décision sans action | `HERMES_HA_A_BLANC=1 HERMES_HA_SIMULER=muet hermes-ha tic` (×5) | journal : « A BLANC : bascule propre non executee » |
| Démarrage interdit | `pct start 201` | « REFUS : CT101 a la main » |
| Bascule et retour réels | `hermes-ha bascule` puis `hermes-ha retour` | le service répond des deux côtés, rien de perdu |

`HERMES_HA_SIMULER=mort` simule un nœud principal mort ; à n'utiliser qu'avec `HERMES_HA_A_BLANC=1`.
Pendant ces essais, arrêter `hermes-ha.timer` sur le nœud du secours, sinon le passage réel suivant remet le
compteur d'échecs à zéro.

## Mesures et limites

Mesuré sur l'installation d'origine : copie périodique 118 s, bascule voulue 142 s de coupure, retour 110 s.

- **Bascule d'urgence** : ce qui s'est passé depuis la dernière copie (30 min au plus) est perdu. Sur
  l'installation d'origine, elle n'a été vérifiée qu'en simulation (`HERMES_HA_SIMULER=mort` à blanc), pas en
  coupant réellement le nœud.
- Si le nœud du principal est coupé du réseau sans être éteint, puis revient, les deux conteneurs peuvent se
  croiser une minute au plus, le temps que la garde arrête le principal.
- Pendant une sauvegarde du principal, le conteneur est verrouillé : une bascule propre à ce moment échoue,
  l'état passe à 3.
- La copie périodique prend un instantané à chaud : une base SQLite y est dans l'état d'une coupure de courant.
  La bascule propre et le retour, eux, copient un conteneur arrêté.
- Un jeton d'accès renouvelé sur le principal après la dernière copie n'est pas sur le secours : après une
  bascule d'urgence, une reconnexion du service à ses fournisseurs peut être nécessaire.
- Un seul couple principal/secours par cluster (chemins et verrous fixes).
