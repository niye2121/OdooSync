# -*- coding: utf-8 -*-
"""
Portal controller for project-related pages.
Provides "My Projects" functionality in the portal.
"""

from odoo import http
from odoo.http import request
from odoo.addons.portal.controllers.portal import CustomerPortal, pager as portal_pager


class CustomerPortalProjects(CustomerPortal):
    """Extend CustomerPortal to add project-related functionality."""

    def _prepare_home_portal_values(self, counters):
        """Add project count to portal home values."""
        values = super()._prepare_home_portal_values(counters)
        partner = request.env.user.partner_id
        
        # Count projects linked to the current partner
        project_count = request.env['project.project'].sudo().search_count([
            ('partner_id', '=', partner.id)
        ])
        values['project_count'] = project_count
        
        return values

    def _get_projects_domain(self):
        """Get domain for filtering projects for the current partner."""
        partner = request.env.user.partner_id
        return [('partner_id', '=', partner.id)]

    @http.route(['/my/projects', '/my/projects/page/<int:page>'], 
                type='http', auth="user", website=True)
    def portal_my_projects(self, page=1, sortby=None, **kw):
        """Display projects list page for the current partner."""
        values = self._prepare_portal_layout_values()
        
        # Get projects for the current partner
        projects_domain = self._get_projects_domain()
        
        # Search for projects
        projects = request.env['project.project'].sudo().search(projects_domain)
        
        # Prepare context for template
        values.update({
            'projects': projects,
            'page_name': 'projects',
            'default_url': '/my/projects',
        })
        
        return request.render('odoo_sync_connector.portal_my_projects', values)

    @http.route(['/my/project/<int:project_id>'], 
                type='http', auth="user", website=True)
    def portal_project_page(self, project_id=None, **kw):
        """Display project details page with tasks."""
        values = self._prepare_portal_layout_values()
        
        # Get the project and verify access
        project = request.env['project.project'].sudo().browse(project_id)
        
        if not project.exists():
            return request.not_found()
        
        # Check if the current partner has access to this project
        partner = request.env.user.partner_id
        
        # More flexible access control - check if partner is linked to project or any of its tasks
        has_access = False
        # Check if partner is the project's partner
        if project.partner_id == partner:
            has_access = True
        # Check if partner is assigned to any task in the project
        elif any(partner in t.user_ids.partner_id for t in project.task_ids):
            has_access = True
        
        if not has_access:
            return request.not_found()
        
        # Prepare context for template
        values.update({
            'project': project,
            'page_name': 'projects',
            'default_url': '/my/projects',
        })
        
        return request.render('odoo_sync_connector.portal_project_page', values)

    @http.route(['/my/project/task/<int:task_id>'], 
                type='http', auth="user", website=True)
    def portal_task_page(self, task_id=None, **kw):
        """Display task details page with timesheets."""
        values = self._prepare_portal_layout_values()
        
        # Get the task and verify access
        task = request.env['project.task'].sudo().browse(task_id)
        
        if not task.exists():
            return request.not_found()
        
        # Check if the current partner has access to this task's project
        partner = request.env.user.partner_id
        
        # More flexible access control - check if partner is linked to project or task
        has_access = False
        if task.project_id:
            # Check if partner is the project's partner
            if task.project_id.partner_id == partner:
                has_access = True
            # Check if partner is assigned to the task
            elif partner in task.user_ids.partner_id:
                has_access = True
            # Check if partner is assigned to any task in the project
            elif any(partner in t.user_ids.partner_id for t in task.project_id.task_ids):
                has_access = True
        
        if not has_access:
            return request.not_found()
        
        # Prepare context for template
        values.update({
            'task': task,
            'project': task.project_id,
            'page_name': 'projects',
            'default_url': '/my/projects',
        })
        
        return request.render('odoo_sync_connector.portal_task_page', values)
