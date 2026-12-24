#!/usr/bin/env python3
"""Supervision Zabbix de la HA Hermes : elements et declencheurs (idempotent).

Usage : ZBX_SECRETS=/chemin/secrets.json ZBX_HOTE_SECOURS=pve-b ZBX_HOTE_PRINCIPAL=pve-a \
            python3 -I zabbix-hermes-ha.py [--etat]
ZBX_HOTE_SECOURS et ZBX_HOTE_PRINCIPAL sont les noms des hotes Zabbix des deux noeuds Proxmox.
Le fichier de secrets contient {"api_url": "...", "token": "..."} ; rien n'est affiche.
Les elements lisent les fichiers ecrits par /usr/local/sbin/hermes-ha sur les deux noeuds :
  /var/lib/hermes-ha/etat                 0 principal OK, 1 principal muet, 2 secours actif,
                                          3 bascule bloquee, 4 secours actif mais KO, 5 pause
  /var/lib/hermes-ha/message              phrase lisible
  /var/lib/hermes-ha/battement            touche a chaque passage de la minuterie
  /var/lib/hermes-ha/derniere-synchro-ok  touche apres chaque copie reussie
L'envoi des alertes reste celui de vos actions Zabbix.
"""
import json, os, sys, urllib.request

for v in ('ZBX_SECRETS', 'ZBX_HOTE_SECOURS', 'ZBX_HOTE_PRINCIPAL'):
    if not os.environ.get(v):
        raise SystemExit('variable %s absente (voir l\'usage en tete de fichier)' % v)
SECOURS, PRINCIPAL = os.environ['ZBX_HOTE_SECOURS'], os.environ['ZBX_HOTE_PRINCIPAL']
D = '/var/lib/hermes-ha'
S = json.load(open(os.environ['ZBX_SECRETS']))
URL = S['api_url']


def call(method, params):
    req = urllib.request.Request(URL, json.dumps({'jsonrpc': '2.0', 'method': method, 'params': params, 'id': 1}).encode(),
                                 {'Content-Type': 'application/json-rpc', 'Authorization': 'Bearer ' + S['token']})
    r = json.load(urllib.request.urlopen(req, timeout=25))
    if 'error' in r:
        raise SystemExit('ERREUR API %s : %s' % (method, json.dumps(r['error'], ensure_ascii=False)[:400]))
    return r['result']


def hote(nom):
    h = call('host.get', {'filter': {'host': [nom]}, 'output': ['hostid'], 'selectInterfaces': ['interfaceid', 'type', 'main']})
    if not h:
        raise SystemExit('hote Zabbix introuvable : ' + nom)
    itf = [i for i in h[0]['interfaces'] if i['type'] == '1' and i['main'] == '1'][0]
    return h[0]['hostid'], itf['interfaceid']


TAGS = [{'tag': 'service', 'value': 'hermes-ha'}]


def element(nom_hote, key, name, value_type, delay, units='', description=''):
    hostid, itf = hote(nom_hote)
    params = {'name': name, 'key_': key, 'type': 0, 'value_type': value_type, 'delay': delay, 'units': units,
              'history': '31d', 'description': description, 'tags': TAGS}
    if value_type == 4:
        params['trends'] = '0'
    ex = call('item.get', {'hostids': [hostid], 'filter': {'key_': key}, 'output': ['itemid']})
    if ex:
        call('item.update', dict(params, itemid=ex[0]['itemid']))
        return ex[0]['itemid'], 'a jour'
    r = call('item.create', dict(params, hostid=hostid, interfaceid=itf))
    return r['itemids'][0], 'cree'


def declencheur(description, expression, priority, comments, opdata=''):
    params = {'description': description, 'expression': expression, 'priority': priority, 'comments': comments,
              'opdata': opdata, 'manual_close': 0, 'tags': TAGS}
    ex = call('trigger.get', {'filter': {'description': [description]}, 'output': ['triggerid']})
    if ex:
        call('trigger.update', dict(params, triggerid=ex[0]['triggerid']))
        return ex[0]['triggerid'], 'a jour'
    return call('trigger.create', params)['triggerids'][0], 'cree'


K_ETAT = 'vfs.file.contents[%s/etat]' % D
K_MSG = 'vfs.file.contents[%s/message]' % D
K_BAT = 'vfs.file.time[%s/battement,modify]' % D
K_SYN = 'vfs.file.time[%s/derniere-synchro-ok,modify]' % D
E, M, B, Y = ('/%s/%s' % (SECOURS, k) for k in (K_ETAT, K_MSG, K_BAT, K_SYN))
BP = '/%s/%s' % (PRINCIPAL, K_BAT)
AVEC_MSG = ' and length(last(%s))>=0' % M      # amene le message dans l'alerte ({ITEM.LASTVALUE2})
RUNBOOK = 'Etat : « hermes-ha etat » sur le noeud du secours ; journal /var/log/hermes-ha.log.'

if '--etat' in sys.argv:
    for nom in (SECOURS, PRINCIPAL):
        hostid, _ = hote(nom)
        for i in call('item.get', {'hostids': [hostid], 'search': {'key_': D}, 'output': ['name', 'key_', 'lastvalue', 'lastclock', 'state', 'error']}):
            print('%-12s %-58s = %-60s %s' % (nom, i['key_'], i['lastvalue'][:60], ('NON SUPPORTE : ' + i['error'][:60]) if i['state'] == '1' else ''))
    for t in call('trigger.get', {'tags': TAGS, 'output': ['description', 'priority', 'value', 'status', 'state']}):
        print('declencheur g%s valeur=%s %s' % (t['priority'], t['value'], t['description']))
    sys.exit(0)

print(element(SECOURS, K_ETAT, 'Hermes HA : état (0 principal OK, 1 principal muet, 2 secours actif, 3 bascule bloquée, 4 secours KO, 5 pause)', 3, '1m',
              description='Écrit chaque minute par hermes-ha.timer (/usr/local/sbin/hermes-ha tic) sur le nœud du secours.'))
print(element(SECOURS, K_MSG, 'Hermes HA : message', 4, '1m', description='Phrase lisible qui accompagne l\'état.'))
print(element(SECOURS, K_BAT, 'Hermes HA : dernier passage de la surveillance', 3, '1m', 'unixtime',
              'Fichier touché à chaque passage de hermes-ha.timer sur le nœud du secours.'))
print(element(SECOURS, K_SYN, 'Hermes HA : dernière copie réussie vers le secours', 3, '5m', 'unixtime',
              'Fichier touché après chaque copie réussie du principal vers le secours (hermes-ha-synchro.timer, toutes les 30 min).'))
print(element(PRINCIPAL, K_BAT, 'Hermes HA : dernier passage de la garde', 3, '1m', 'unixtime',
              'Fichier touché à chaque passage de hermes-ha.timer sur le nœud du principal (la garde arrête le principal si le secours a la main).'))

print(declencheur('Hermes : le principal ne répond plus (bascule automatique imminente)', 'last(%s)=1%s' % (E, AVEC_MSG), 4,
                  'Le principal ne répond plus sur son adresse de service depuis SEUIL_ALERTE minutes. '
                  'Sans retour, le secours démarre automatiquement à SEUIL_BASCULE minutes. ' + RUNBOOK, '{ITEM.LASTVALUE2}'))
print(declencheur('Hermes : bascule faite, le secours est actif', 'last(%s)=2%s' % (E, AVEC_MSG), 4,
                  'Le service tourne sur le secours. Chercher la cause de la panne du principal, puis revenir : '
                  '« hermes-ha retour » sur le nœud du secours (pas de retour automatique). ' + RUNBOOK, '{ITEM.LASTVALUE2}'))
print(declencheur('Hermes : bascule automatique bloquée, action manuelle requise', 'last(%s)=3%s' % (E, AVEC_MSG), 5,
                  'Le principal ne répond plus et la bascule n\'a pas été faite (pas de quorum, nœud principal ni mort ni joignable, '
                  'ou bascule précédente ratée). Le message dit pourquoi. ' + RUNBOOK, '{ITEM.LASTVALUE2}'))
print(declencheur('Hermes : le secours est actif mais ne répond pas', 'last(%s)=4%s' % (E, AVEC_MSG), 5,
                  'Le secours a la main et le service ne répond pas : plus aucune instance en service. ' + RUNBOOK, '{ITEM.LASTVALUE2}'))
print(declencheur('Hermes HA : bascule automatique en pause', 'last(%s)=5%s' % (E, AVEC_MSG), 1,
                  'Pause posée par « hermes-ha pause <minutes> » (maintenance). Elle se lève seule ; « hermes-ha reprise » la lève tout de suite.',
                  '{ITEM.LASTVALUE2}'))
print(declencheur('Hermes HA : surveillance muette depuis 5 min (plus de bascule automatique)',
                  'now()-last(%s)>300 or nodata(%s,10m)=1' % (B, B), 4,
                  'hermes-ha.timer ne passe plus sur le nœud du secours (ou son agent Zabbix ne répond plus) : '
                  'personne ne surveille le principal. ' + RUNBOOK))
print(declencheur('Hermes HA : aucune copie réussie vers le secours depuis plus de 2 h',
                  '(now()-last(%s)>7200 or nodata(%s,1h)=1) and last(%s)=0' % (Y, Y, E), 3,
                  'hermes-ha-synchro.timer (nœud du secours, toutes les 30 min) n\'a pas réussi : en cas de panne du nœud principal, '
                  'le secours repartirait d\'une copie ancienne. ' + RUNBOOK))
print(declencheur('Hermes HA : garde muette depuis 10 min sur le nœud du principal',
                  'now()-last(%s)>600 or nodata(%s,15m)=1' % (BP, BP), 2,
                  'hermes-ha.timer ne passe plus sur le nœud du principal (ou le nœud est arrêté). ' + RUNBOOK))
