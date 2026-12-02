# -*- coding: utf-8 -*-
{
    'name': 'Goals: product sales',
    'version': '18.0.1.0.0',
    'category': 'Communications',
    'summary': 'Count the sales of one product towards a goal: value and number of orders',
    'description': """
Adds two things a goal can count: the sales value of one product, and the
number of orders that include it. Only confirmed orders dated inside the
goal's period count.
""",
    'author': 'XR Co.',
    'license': 'LGPL-3',
    'depends': ['comm_goals', 'sale'],
    'data': ['views/comm_goal_views.xml'],
    'installable': True,
    'auto_install': True,
}
