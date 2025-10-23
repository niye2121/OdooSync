# -*- coding: utf-8 -*-
from odoo import models, fields, api
from .sync_mixin import SyncMixin
import logging

_logger = logging.getLogger(__name__)

class ResUsers(models.Model, SyncMixin):
    _inherit = 'res.users'
    
    # SyncMixin provides: remote_id, last_sync, sync_source fields automatically
    
    # Add sync lock fields directly to prevent database errors
    sync_lock = fields.Boolean(default=False, copy=False, help="Prevents sync loops")
    sync_lock_time = fields.Datetime(copy=False, help="Timestamp when sync lock was set")

    # All sync methods (create, write, unlink, _should_sync_record, etc.) 
    # are now provided by SyncMixin automatically!

    def _prepare_sync_vals(self):
        return {
            'name': self.name,
            'login': self.login,
            'email': self.email or False,
            'active': self.active,
            'groups_id': [(6, 0, self.groups_id.ids)],
        }
