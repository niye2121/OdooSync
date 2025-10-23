# -*- coding: utf-8 -*-
"""
SyncMixin - Base class for all Odoo models that need sync functionality.

This mixin provides all the common sync methods that are duplicated across
project_task, res_partner, res_users, hr_employee, mail_alias, etc.

Usage:
    class ProjectTask(models.Model, SyncMixin):
        _inherit = 'project.task'
        # All sync methods are automatically available!
"""

from odoo import models, fields, api
from .sync_helper import SyncHelper
import logging
import time

_logger = logging.getLogger(__name__)


class SyncMixin(models.AbstractModel):
    """
    Abstract mixin that provides sync functionality to any Odoo model.
    
    This eliminates code duplication across all sync-enabled models and
    provides a consistent, optimized sync experience.
    """
    _name = 'sync.mixin'
    _description = 'Sync Mixin for Odoo Models'
    
    # Make SyncHelper available as a class attribute
    SyncHelper = SyncHelper
    
    # Common sync fields that all models should have
    remote_id = fields.Integer(copy=False, help="Remote record ID for sync")
    last_sync = fields.Datetime(help="Last sync timestamp")
    sync_source = fields.Selection([
        ('local', 'Local'),
        ('remote', 'Remote')
    ], default='local', copy=False, help="Indicates if this record was created locally or synced from remote")
    
    # Professional sync loop prevention fields
    # Note: These fields will be created when the module is updated
    sync_lock = fields.Boolean(
        default=False, 
        copy=False, 
        help="Prevents sync loops - set to True when syncing, cleared when done"
    )
    sync_lock_time = fields.Datetime(
        copy=False, 
        help="Timestamp when sync lock was set (auto-expires after 5 minutes)"
    )
    
    # =============================================================================
    # MAIN ENTRY POINTS (Delegates to helpers)
    # =============================================================================
    
    @api.model_create_multi
    def create(self, vals_list):
        """Create records with sync support."""
        records = super().create(vals_list)
        
        for record, vals in zip(records, vals_list):
            if self._should_sync_record(record, vals):
                self._sync_record(record, vals)
        
        return records
    
    def write(self, vals):
        """Update records with sync support."""
        res = super().write(vals)
        
        for rec in self:
            if rec._should_sync_update(rec, vals):
                rec._sync_update_record(rec, vals)
        
        return res
    
    def unlink(self):
        """Delete records with sync support."""
        for rec in self:
            rec._sync_delete_record(rec)
        return super().unlink()
    
    # =============================================================================
    # DECISION LOGIC (Focused & Clear)
    # =============================================================================
    
    def _should_sync_record(self, record, vals):
        """Check if record should be synced on creation."""
        # Skip if this is a sync operation (prevent loops)
        if vals.get('_sync_operation') or self.env.context.get('from_sync'):
            _logger.info(f"⏭️ Skipping sync for {record._name} ID {record.id} (sync operation from remote)")
            return False
        
        # Skip if explicitly marked to skip
        if self.env.context.get('skip_sync'):
            return False
        
        # Skip if already has remote_id (came from remote sync)
        if vals.get('remote_id'):
            _logger.info(f"⏭️ Skipping sync for {record._name} (already has remote_id: {vals.get('remote_id')})")
            return False
        
        # Skip if marked as coming from remote sync
        if vals.get('sync_source') == 'remote':
            _logger.info(f"⏭️ Skipping sync for {record._name} (sync_source=remote in vals)")
            return False
        
        # Check if there's an active configuration
        active_config = self.env['sync.config'].search([('active', '=', True)], limit=1)
        if not active_config:
            return False
        
        return True
    
    def _should_sync_update(self, record, vals):
        """Check if record should be synced on update."""
        # Skip if from sync context
        if self.env.context.get('from_sync'):
            _logger.info(f"⏭️ Skipping sync update for {record._name} '{getattr(record, 'name', record.id)}' (from_sync context)")
            return False
        
        # Skip if record is from remote sync
        if hasattr(record, 'sync_source') and record.sync_source == 'remote':
            _logger.info(f"⏭️ Skipping sync update for {record._name} '{getattr(record, 'name', record.id)}' (sync_source=remote)")
            return False
        
        # Skip if explicitly marked to skip
        if self.env.context.get('skip_sync'):
            return False
        
        # Skip if only updating sync-related fields (prevent infinite loops)
        if self._is_only_sync_fields_update(vals):
            _logger.info(f"⏭️ Skipping sync for {record._name} '{getattr(record, 'name', record.id)}' (only sync/system fields update)")
            return False
        
        return True
    
    def _is_only_sync_fields_update(self, vals):
        """Check if only sync-related fields are being updated."""
        sync_fields = {
            'remote_id', 'last_sync', 'sync_source', 'write_date', 'write_uid', 
            'create_date', 'create_uid', 'is_synced_to_remote'
        }
        return set(vals.keys()).issubset(sync_fields)
    
    def _is_emergency_brake_triggered(self, record):
        """Check if emergency brake is triggered for this record."""
        sync_count_key = f"_sync_count_{record._name}_{record.id}"
        
        if hasattr(self.env, sync_count_key):
            sync_count = getattr(self.env, sync_count_key)
            if sync_count >= 3:
                _logger.warning(f"🚨 Emergency brake: {record._name} {getattr(record, 'name', record.id)} synced {sync_count} times - stopping")
                return True
            setattr(self.env, sync_count_key, sync_count + 1)
        else:
            setattr(self.env, sync_count_key, 1)
        
        return False
    
    def _is_sync_disabled_globally(self):
        """Check if sync is disabled globally."""
        if not hasattr(self.env, '_sync_disabled') or not self.env._sync_disabled:
            return False
        
        # Check if the disable period has expired
        if hasattr(self.env, '_sync_disabled_until'):
            if time.time() > self.env._sync_disabled_until:
                self.env._sync_disabled = False
                delattr(self.env, '_sync_disabled_until')
                _logger.info("✅ Sync re-enabled after cooldown period")
                return False
            else:
                _logger.info(f"⏭️ Sync disabled globally due to previous failures")
                return True
        
        return True
    
    # =============================================================================
    # SYNC ORCHESTRATION (Clean & Error-Safe)
    # =============================================================================
    
    def _sync_record(self, record, vals):
        """Sync a single record on creation."""
        try:
            sync_vals = record._prepare_sync_vals()
            remote_id = SyncHelper.sync_create(self.env, record, sync_vals)
            
            if remote_id:
                self._update_record_after_sync(record, remote_id)
                
        except Exception as e:
            self._handle_sync_error(record, e, 'creation')
    
    def _sync_update_record(self, record, vals):
        """Sync a single record update."""
        try:
            # Check emergency brake
            if self._is_emergency_brake_triggered(record):
                return
            
            # Check if sync is disabled globally
            if self._is_sync_disabled_globally():
                return
            
            SyncHelper.sync_update(self.env, record, vals)
            
        except Exception as e:
            self._handle_sync_error(record, e, 'update')
    
    def _sync_delete_record(self, record):
        """Sync delete a single record."""
        try:
            SyncHelper.sync_delete(self.env, record)
        except Exception as e:
            self._handle_sync_error(record, e, 'deletion')
    
    def _update_record_after_sync(self, record, remote_id):
        """Update record with sync metadata after successful sync."""
        rid = remote_id[0] if isinstance(remote_id, (list, tuple)) else remote_id
        record.with_context(skip_sync=True).write({
            'remote_id': rid,
            'sync_source': 'local',
            'last_sync': fields.Datetime.now()
        })
    
    def _handle_sync_error(self, record, error, operation):
        """Handle sync errors with appropriate logging."""
        record_name = getattr(record, 'name', record.id)
        _logger.error(f"❌ Sync {operation} failed for {record._name} '{record_name}': {error}")
    
    # =============================================================================
    # FIELD PROCESSING (Optimized & Reusable)
    # =============================================================================
    
    def _prepare_sync_vals(self):
        """Prepare sync values for the record."""
        sync_vals = {}
        
        for field_name, field in self._fields.items():
            if self._should_skip_field(field_name, field):
                continue
            
            try:
                value = getattr(self, field_name)
                processed_value = self._process_field_value(field, value, field_name)
                if processed_value is not None:
                    sync_vals[field_name] = processed_value
            except Exception as e:
                _logger.warning(f"⚠️ Could not prepare field '{field_name}' for sync: {e}")
        
        return sync_vals
    
    def _should_skip_field(self, field_name, field):
        """Check if field should be skipped in sync."""
        # Skip internal fields
        internal_fields = [
            'remote_id', 'last_sync', 'sync_source', 'id', 
            'create_date', 'write_date', 'create_uid', 'write_uid'
        ]
        
        # Skip problematic fields
        problematic_fields = [
            'message_ids', 'activity_ids', 'message_follower_ids',
            'message_channel_ids', 'message_partner_ids', 'activity_summary',
            'activity_type_id', 'activity_date_deadline', 'activity_user_id',
            'activity_note', 'activity_state', 'message_needaction', 'message_has_error',
            'message_attachment_count', 'message_main_attachment_id', 'message_is_follower',
            'message_follower_count', 'message_partner_count', 'message_channel_count',
            'message_unread', 'message_unread_counter', 'message_needaction_counter',
            'message_has_error_counter', 'timesheet_ids', 'is_synced_to_remote'
        ]
        
        return (field_name in internal_fields or
                field_name in problematic_fields or
                field.compute or
                field.related or
                field.type == 'one2many' or
                not hasattr(self, field_name))
    
    def _process_field_value(self, field, value, field_name):
        """Process field value for sync based on field type."""
        if field.type == 'many2one':
            return self._process_many2one_field(value, field_name)
        elif field.type == 'many2many':
            return self._process_many2many_field(value, field_name)
        elif field.type in ('date', 'datetime'):
            return self._process_date_field(value, field.type)
        else:
            return value
    
    def _process_many2one_field(self, value, field_name):
        """Process many2one field value."""
        if not value:
            return False
        
        # Special handling for specific field types
        if field_name == 'partner_id':
            return SyncHelper._ensure_partner_exists(self.env, value)
        elif field_name == 'user_id':
            return SyncHelper._ensure_user_exists(self.env, value)
        elif field_name in ['project_id', 'task_id', 'stage_id', 'parent_id']:
            # For project-related fields, try to get remote_id or use local ID
            return value.remote_id if hasattr(value, 'remote_id') and value.remote_id else value.id
        else:
            # Generic many2one handling
            return value.remote_id if hasattr(value, 'remote_id') and value.remote_id else value.id
    
    def _process_many2many_field(self, value, field_name):
        """Process many2many field value."""
        if not value:
            return [(6, 0, [])]
        
        if field_name == 'user_ids':
            # Special handling for user_ids
            return self._process_user_ids_field(value)
        else:
            # Generic many2many handling
            return self._process_generic_many2many_field(value, field_name)
    
    def _process_user_ids_field(self, value):
        """Process user_ids field specifically."""
        remote_user_ids = []
        for user in value:
            if hasattr(user, 'remote_id') and user.remote_id:
                remote_user_ids.append(user.remote_id)
            else:
                remote_user_id = SyncHelper._ensure_user_exists(self.env, user)
                if remote_user_id:
                    remote_user_ids.append(remote_user_id)
        
        return [(6, 0, remote_user_ids)]
    
    def _process_generic_many2many_field(self, value, field_name):
        """Process generic many2many field."""
        remote_ids = []
        for item in value:
            if hasattr(item, 'remote_id') and item.remote_id:
                remote_ids.append(item.remote_id)
            else:
                remote_ids.append(item.id)
        
        return [(6, 0, remote_ids)]
    
    def _process_date_field(self, value, field_type):
        """Process date/datetime field value."""
        if value and hasattr(value, 'strftime'):
            if field_type == 'datetime':
                return value.strftime('%Y-%m-%d %H:%M:%S')
            else:
                return value.strftime('%Y-%m-%d')
        return value
