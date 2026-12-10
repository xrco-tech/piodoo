# -*- coding: utf-8 -*-
{
    'name': 'Chat2Work Workspace',
    'version': '18.0.2.13.0',
    'category': 'Human Resources/Recruitment',
    'summary': 'One screen for agents: conversations, candidates, job listings, bookings and an AI sidekick',
    'description': """
Chat2Work Workspace
===================
A single screen for Chat2Work agents, laid out like Discuss: a rail of
sections, a list, the selected record and an information card.

- Conversations: one thread per candidate across WhatsApp, SMS, USSD and the
  CV page, with the stage, callback request, call buttons and a reply box.
  The Emails filter lists the mail of a mailbox set to "Show new emails in:
  Chat2Work workspace" (on the incoming mail server), to read and answer.
- Candidates: the pipeline by stage with follow-up filters, and lists by CV,
  jobs to send and ID check. Running an ID check, its history and the
  VerifyNow credits are on the candidate's information card.
- Job listings: verification and suggested candidates.
- Bookings: interview slots and who is booked into them.
- Alerts: an icon in the top bar counts who is waiting (a reply, a callback, or
  a WhatsApp from someone who isn't a candidate yet), with a pop-up, a sound and
  an optional desktop notification for each new one. People in the "emailed when
  someone is left waiting" group get an email after 15 minutes
  (chat2work_workspace.waiting_email_minutes; 0 turns it off).
- Sidekick: a chat for agents about candidates, callbacks, CVs, bookings, ID
  checks and how the Workspace works. It works like the Contact Centre's
  Sidekick: it answers by calling look-up tools, and what it looked at is
  listed beside the chat. Every tool only reads: lists are counted by the
  server, how-to answers come from the Agent Notes, and it never sends or
  changes anything.

The Dashboard menu shows what needs an agent now (replies, callbacks, jobs to
check, ID checks, numbers that are not candidates) and how things stand:
candidates by stage, new candidates per day, CVs, reply times, ID checks, jobs
and the next bookings. The Team menu is the Team report (comm_agent_activity):
what each agent did, how fast and how well. The app's menus are Workspace,
Dashboard, Team and Configuration; every other screen is under Configuration.

Uses the existing Chat2Work models and actions. Its own data is each agent's
sidekick chats (with what the sidekick looked at) and the agent notes.
    """,
    'author': 'XR Co.',
    'website': 'https://github.com/xrco-tech/piodoo',
    'license': 'LGPL-3',
    'depends': ['chat2work', 'chat2work_contact', 'chat2work_jobs', 'chat2work_verify', 'chat2work_ucx',
                'comm_agent_activity', 'sediba', 'comm_chatbot_email'],
    'data': [
        'security/ir.model.access.csv',
        'security/chat2work_workspace_security.xml',
        'views/chat2work_workspace_views.xml',
        'data/chat2work_agent_note_data.xml',
        'data/chat2work_alerts_data.xml',
        'data/chat2work_reference_data.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'chat2work_workspace/static/src/workspace/workspace.scss',
            'chat2work_workspace/static/src/workspace/markdown.js',
            'chat2work_workspace/static/src/workspace/workspace.js',
            'chat2work_workspace/static/src/workspace/workspace.xml',
            'chat2work_workspace/static/src/alerts/alerts_service.js',
            'chat2work_workspace/static/src/alerts/alerts_systray.js',
            'chat2work_workspace/static/src/alerts/alerts_systray.xml',
            'chat2work_workspace/static/src/alerts/alerts_systray.scss',
            'chat2work_workspace/static/src/dashboard/dashboard.scss',
            'chat2work_workspace/static/src/dashboard/dashboard.js',
            'chat2work_workspace/static/src/dashboard/dashboard.xml',
        ],
        'web.assets_web_dark': [
            'chat2work_workspace/static/src/workspace/workspace.dark.scss',
        ],
    },
    'installable': True,
}
