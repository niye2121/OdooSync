# -*- coding: utf-8 -*-
from odoo import models, fields, api
from .sync_mixin import SyncMixin
import logging

_logger = logging.getLogger(__name__)

class MailAlias(models.Model, SyncMixin):
    _inherit = 'mail.alias'
    
    # SyncMixin provides: remote_id, last_sync, sync_source fields automatically

    # All sync methods (create, write, unlink, _should_sync_record, etc.) 
    # are now provided by SyncMixin automatically!
    
    def _should_sync_record(self, record, vals):
        """Override to add alias-specific sync logic."""
        # Call parent method first
        if not super()._should_sync_record(record, vals):
            return False
        
        # Skip sync for aliases during creation - they are handled by project sync
        _logger.info(f"ℹ️ Skipping alias sync during creation - will be handled by project sync")
        return False
    
    def _should_sync_update(self, record, vals):
        """Override to add alias-specific update logic."""
        # Call parent method first
        if not super()._should_sync_update(record, vals):
            return False
        
        # Only sync if the record has a remote_id (is linked)
        if not record.remote_id:
            return False
        
        return True
    
    def _sync_update_record(self, record, vals):
        """Override to add alias-specific update sync logic."""
        try:
            _logger.info(f"🔄 Syncing alias update for {record.alias_name} (local ID: {record.id}, remote ID: {record.remote_id})")
            self.SyncHelper.sync_update(self.env, record, vals)
        except Exception as e:
            if 'MissingError' in str(type(e).__name__) or 'Record does not exist' in str(e):
                _logger.warning(f"⚠️ Remote alias {record.remote_id} no longer exists - clearing remote_id and stopping sync")
                # Clear the remote_id since the remote record no longer exists
                record.with_context(skip_sync=True).write({'remote_id': False})
            else:
                _logger.error(f"❌ Failed to sync alias update: {str(e)}")
    
    def _sync_delete_record(self, record):
        """Override to add alias-specific delete sync logic."""
        # Only sync deletion if the record has a remote_id (is linked)
        if not record.remote_id or self.env.context.get('skip_sync'):
            return
        
        try:
            _logger.info(f"🔄 Syncing alias deletion for {record.alias_name} (local ID: {record.id}, remote ID: {record.remote_id})")
            self.SyncHelper.sync_delete(self.env, record)
        except Exception as e:
            _logger.error(f"❌ Failed to sync alias deletion: {str(e)}")

    def _prepare_sync_vals(self):
        """Override to add alias-specific field processing."""
        sync_vals = super()._prepare_sync_vals()
        _logger.info(f"🔄 Alias sync vals: {list(sync_vals.keys())}")
        return sync_vals
    
    def _process_many2one_field(self, value, field_name):
        """Override to add alias-specific many2one processing."""
        if not value:
            return False
        
        if field_name == 'company_id':
            # Company ID should be the same on both sides
            return value.id
        else:
            # Use parent method for other fields
            return super()._process_many2one_field(value, field_name)
