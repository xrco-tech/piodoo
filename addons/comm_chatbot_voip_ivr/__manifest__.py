# -*- coding: utf-8 -*-
{
    'name': 'Comm Chatbot — Call menu',
    'version': '18.0.1.0.0',
    'category': 'Communications',
    'summary': 'A flow answers the phone line: it speaks, the caller presses keys',
    'description': """
Call menu
=========
A flow connected to a VoIP line answers the calls that come in on it. Each
step is spoken (a computer voice, or a recording put on the step), the caller
presses keys, and a hand-over takes a call back request.

The phone exchange side lives in services/dialer_ari: it asks this add-on
what to play and tells it which keys were pressed.
    """,
    'author': 'XR Co.',
    'website': 'https://github.com/xrco-tech/piodoo',
    'license': 'LGPL-3',
    'depends': ['comm_chatbot_voip'],
    'data': [
        'security/ir.model.access.csv',
        'views/comm_voip_ivr_views.xml',
    ],
    'installable': True,
}
