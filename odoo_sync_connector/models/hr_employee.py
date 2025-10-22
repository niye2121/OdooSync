# -*- coding: utf-8 -*-
from odoo import models, fields, api
from .sync_mixin import SyncMixin
import logging

_logger = logging.getLogger(__name__)

class HrEmployee(models.Model, SyncMixin):
    _inherit = 'hr.employee'
    
    # SyncMixin provides: remote_id, last_sync, sync_source fields automatically

    # All sync methods (create, write, unlink, _should_sync_record, etc.) 
    # are now provided by SyncMixin automatically!
    
    def _prepare_sync_vals(self):
        """Prepare sync values for hr.employee."""
        return {
            'name': self.name,
            'work_email': self.work_email or False,
            'work_phone': self.work_phone or False,
            'active': self.active,
            'user_id': self.user_id.id if self.user_id else False,
            'department_id': self.department_id.id if self.department_id else False,
        }
