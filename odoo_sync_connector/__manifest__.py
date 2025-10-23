# -*- coding: utf-8 -*-
{
    'name': 'Odoo Sync Connector',
    'version': '1.0.4',
    'summary': 'Bidirectional real-time sync between Odoo servers',
    'description': 'Synchronize projects, tasks, stages, and timesheets between Odoo Enterprise and Community in real-time using API keys.',
    'author': 'Nigist Mamo',
    'website': 'https://www.odoo.com',
    'category': 'Tools',
    'depends': ['project', 'hr_timesheet', 'base', 'account', 'hr', 'portal'],
    'data': [
        'security/ir.model.access.csv',
        'security/ir.rule.xml',
        'views/sync_config_view.xml',
        'views/project_project_views.xml',
        'views/portal_project_templates.xml',
    ],
    'demo': [
        'data/demo_data.xml',
    ],
    'installable': True,
    'application': True,
    'license': 'LGPL-3',
}
