# Dialer ARI bridge service

Turns queued `comm.voip.call` rows (created by the Odoo dialer pacer for
`provider=asterisk` accounts) into real calls via Asterisk ARI: originate →
AMD → bridge to a Ready agent, then write the outcome back to Odoo.

## Run (with the Asterisk overlay)
    cp ../../asterisk/env.sample ../../.env    # then fill in Vox + host + ARI + Odoo
    docker compose -f docker-compose.yml -f docker-compose.asterisk.yml up -d asterisk dialer_ari

## Needs before it works end-to-end
- A live Asterisk with the Vox trunk registered (../../asterisk).
- An Odoo user (ODOO_USER) + API key with access to comm.voip.call and
  comm.dialer.contact.
- A comm.voip.account (provider=asterisk) filled in: ARI URL/user/pass, trunk.
- Each agent needs a **SIP endpoint** set (res.users.dialer_sip_ext, editable on
  the Dialer Console / agent session as "SIP Endpoint") matching a pjsip.conf
  endpoint. The service bridges to PJSIP/<ext>; Ready agents without an ext are
  skipped. Progressive pre-assigns the agent at dial time; predictive binds a
  Ready agent on answer.
- Remaining TODO in bridge.py: play a compliance message on abandoned/machine
  calls before hangup.

## Call menu (a flow answers the line)

Inbound calls from the trunk are offered to this service first
(`Stasis(comm_dialer,inbound,<number called>)` in `[from-vox]`). It asks Odoo
(`comm.voip.ivr.session`, add-on `comm_chatbot_voip_ivr`) whether a flow
answers that line:

- **No flow**: the call goes straight back to the dialplan (`continue`) and
  the softphones ring, as before. The same happens when Odoo cannot be reached
  or this service is not running.
- **A flow**: the call is answered here. Odoo gives one turn at a time: the
  sounds to play, whether to wait for a key, and for how long. Keys
  (`ChannelDtmfReceived`) and silence are reported back; a key pressed while a
  menu is still being read stops the reading.

Sounds are WAV files (8 kHz, mono) that Odoo keeps and this service writes to
`SOUNDS_DIR` on first use. Asterisk must see the same folder at
`ASTERISK_SOUNDS_DIR`; the compose file mounts `./asterisk/flows-audio` into
both. Deleting that folder's contents is safe: files are fetched again.

Going live needs all three: this service rebuilt, Asterisk recreated (new
volume) with the new `[from-vox]`, and a flow connected to the line in
Interaction Flows. Until a flow is connected nothing changes for callers.
