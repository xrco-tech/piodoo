# -*- coding: utf-8 -*-
{
    'name': 'Goals',
    'version': '18.0.1.4.0',
    'category': 'Communications',
    'summary': 'What a set of campaigns is meant to achieve: counts with targets, tracked over the goal\'s own dates',
    'description': """
Goals
=====
A goal says what one or more campaigns are meant to achieve, and by when.

- A goal has its own first and last day. Counting stops at the end of the
  last day, whatever the campaigns' own dates are.
- What is counted is picked from a list: new candidates, candidates screened,
  CVs built (split by how the CV was made), interviews booked, new contacts,
  campaign messages delivered, people who replied. Each gets a target.
- Every count is for everyone in the period, not only the people a campaign
  reached, and comes straight from the database. No AI is used to count.
- A goal shows how far each count is against its target and against the time
  used so far. It appears on each of its campaigns in the Contact Centre
  workspace and on the campaign form.
- Once the last day has passed the results are kept as they stood.
- Each count that does not depend on the goal's own campaigns gets a
  prediction when it is added: the average of the same count over the three
  periods of the same length before the goal. It is kept, and shown next to
  the target and the result. Plain arithmetic, no AI.
- A count that is not on the list can be described in the manager's own
  words. AI turns the words into a count over an approved list of record
  types and fields, the screen shows in plain words what was understood and
  what it comes to, and it joins the goal only when the manager adds it.
  After that it is a plain database count like the rest. When something
  cannot be counted this way, it says so.
- A draft campaign's audience can be described in the manager's own words
  too. AI turns the words into filters over the approved list of people
  (candidates and contacts), the screen shows how that was read, how many
  people match, the first few and who is left out, and they join the
  campaign only when the manager says so. The database makes the list;
  the AI never sees a name or a number.
- A goal has a report to download: target against result for each count, how
  many of the people counted the campaigns had reached first (information
  only), and what the campaigns cost for people who may see billing.
""",
    'author': 'XR Co.',
    'license': 'LGPL-3',
    'depends': ['contact_centre_workspace'],
    'data': [
        'security/ir.model.access.csv',
        'data/ir_cron.xml',
        'views/comm_goal_views.xml',
        'views/comm_goal_describe_views.xml',
        'views/comm_goal_audience_views.xml',
        'report/comm_goal_report.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'comm_goals/static/src/goals.scss',
            'comm_goals/static/src/goals.xml',
        ],
    },
    'installable': True,
    'application': False,
}
