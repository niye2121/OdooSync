# -*- coding: utf-8 -*-
from odoo import models, fields, api
from .sync_mixin import SyncMixin
import logging

_logger = logging.getLogger(__name__)

class AccountAnalyticLine(models.Model, SyncMixin):
    _inherit = 'account.analytic.line'
    
    # SyncMixin provides: remote_id, last_sync, sync_source fields automatically
    
    # Add sync lock fields directly to prevent database errors
    sync_lock = fields.Boolean(default=False, copy=False, help="Prevents sync loops")
    sync_lock_time = fields.Datetime(copy=False, help="Timestamp when sync lock was set")
    
    # Override sync_source to use Char instead of Selection for compatibility
    sync_source = fields.Char(copy=False, help="Indicates if this record was created locally or synced from remote")

    # All sync methods (create, write, unlink, _should_sync_record, etc.) 
    # are now provided by SyncMixin automatically!
    
    def _should_sync_record(self, record, vals):
        """Override to add timesheet-specific sync logic."""
        # Call parent method first
        if not super()._should_sync_record(record, vals):
            return False
        
        # Skip if from task sync context
        if self.env.context.get('from_task_sync'):
            _logger.info(f"⏭️ Skipping sync for {self._name} (from_task_sync context - handled by task)")
            return False
        
        # Skip if created via task interface and task has remote_id
        if 'task_id' in vals and vals.get('task_id'):
            task = self.env['project.task'].browse(vals.get('task_id'))
            if task.exists() and task.remote_id:
                _logger.info(f"⏭️ Skipping sync for {self._name} (created via task interface - handled by task sync)")
                return False
            else:
                _logger.info(f"🔄 Timesheet created via task interface but task has no remote_id - will sync directly")
        
        return True

    # All sync methods (create, write, unlink, _should_sync_record, etc.) 
    # are now provided by SyncMixin automatically!
    
    # _should_skip_create_sync is now provided by SyncMixin automatically!
    
    # All remaining sync methods are now provided by SyncMixin automatically!

    def write(self, vals):
        """Update timesheets with sync support."""
        _logger.info(f"🕒 -----------###-------Timesheet write: {vals}")
        res = super().write(vals)
        
        # CRITICAL: Only sync if this is NOT from a sync operation
        # This prevents bidirectional sync loops
        if self.env.context.get('from_sync') or self.env.context.get('skip_sync'):
            _logger.info(f"⏭️ Skipping sync for timesheet update (from_sync or skip_sync context)")
            return res
        
        for rec in self:
            if self._should_sync_update(rec, vals):
                self._sync_update_record(rec, vals)
        
        _logger.info(f"🕒 ------------------Timesheet write: {res}")
        return res
    
    def _should_sync_update(self, record, vals):
        """Check if record should be synced on update."""
        # Skip if from sync context
        if self.env.context.get('from_sync'):
            _logger.info(f"⏭️ Skipping sync update for {record._name} '{record.name}' (from_sync context)")
            return False
        
        # Skip if record is from remote sync
        if hasattr(record, 'sync_source') and record.sync_source == 'remote':
            _logger.info(f"⏭️ Skipping sync update for {record._name} '{record.name}' (sync_source=remote)")
            return False
        
        # Skip if explicitly marked to skip
        if self.env.context.get('skip_sync'):
            return False
        
        # Only sync timesheets that have proper project and task context
        if not record.project_id or not record.task_id:
            _logger.warning(f"⚠️ Skipping timesheet update sync - missing project_id ({record.project_id}) or task_id ({record.task_id})")
            return False
        
        return True
    
    def _sync_update_record(self, record, vals):
        """Sync a single record update."""
        try:
            self.SyncHelper.sync_update(self.env, record, vals)
        except Exception as e:
            _logger.error(f"❌ Sync update failed for timesheet '{record.name}': {e}")

    def unlink(self):
        """Delete timesheets with sync support."""
        _logger.info(f"🕒 ------------------Timesheet unlink")
        
        for rec in self:
            self._sync_delete_record(rec)
        
        _logger.info(f"🕒 ------------------Timesheet unlink: {super().unlink()}")
        return super().unlink()
    
    def _sync_delete_record(self, record):
        """Sync delete a single record."""
        try:
            self.SyncHelper.sync_delete(self.env, record)
        except Exception as e:
            _logger.error(f"❌ Sync delete failed for timesheet '{record.name}': {e}")

    def _prepare_sync_vals(self):
        """Dynamic sync values - includes all fields and handles relational fields properly."""
        model_fields = self._fields
        sync_vals = {}
        
        for field_name, field in model_fields.items():
            # Skip internal fields
            if field_name in ['remote_id', 'last_sync', 'sync_source', 'id', 'create_date', 'write_date', 'create_uid', 'write_uid']:
                continue
                
            # Skip computed and related fields
            if field.compute or field.related:
                continue
                
            # Skip one2many fields (handled separately)
            if field.type == 'one2many':
                continue
                
            # Skip if field doesn't exist on this record
            if not hasattr(self, field_name):
                continue
                
            # Skip problematic fields that might not exist on remote server or cause FK violations
            if field_name in ['account_id', 'so_line', 'timesheet_invoice_type', 'timesheet_invoice_id', 
                             'is_timesheet', 'active', 'message_ids', 'activity_ids', 'message_follower_ids',
                             'message_channel_ids', 'message_partner_ids', 'activity_summary', 
                             'activity_type_id', 'activity_date_deadline', 'activity_user_id', 
                             'activity_note', 'activity_state', 'message_needaction', 'message_has_error']:
                continue
                
            try:
                value = getattr(self, field_name)
                
                # Handle Many2one fields
                if field.type == 'many2one':
                    if value:
                        if field_name == 'partner_id':
                            remote_partner_id = self.SyncHelper._ensure_partner_exists(self.env, value)
                            sync_vals[field_name] = remote_partner_id
                        elif field_name == 'user_id':
                            remote_user_id = self.SyncHelper._ensure_user_exists(self.env, value)
                            sync_vals[field_name] = remote_user_id
                        elif field_name == 'employee_id':
                            remote_employee_id = self.SyncHelper._ensure_employee_exists(self.env, value)
                            sync_vals[field_name] = remote_employee_id
                        elif field_name == 'project_id':
                            # Map project_id to remote project ID
                            if hasattr(value, 'remote_id') and value.remote_id:
                                sync_vals[field_name] = value.remote_id
                                _logger.info(f"✅ Mapped project '{value.name}' to remote ID {value.remote_id}")
                            else:
                                sync_vals[field_name] = value.id
                                _logger.warning(f"⚠️ Project '{value.name}' has no remote_id, using local ID {value.id}")
                        elif field_name == 'task_id':
                            # Map task_id to remote task ID
                            if hasattr(value, 'remote_id') and value.remote_id:
                                sync_vals[field_name] = value.remote_id
                                _logger.info(f"✅ Mapped task '{value.name}' to remote ID {value.remote_id}")
                            else:
                                sync_vals[field_name] = value.id
                                _logger.warning(f"⚠️ Task '{value.name}' has no remote_id, using local ID {value.id}")
                        else:
                            # For other Many2one fields, try to get remote_id or use local ID
                            if hasattr(value, 'remote_id') and value.remote_id:
                                sync_vals[field_name] = value.remote_id
                            else:
                                sync_vals[field_name] = value.id
                    else:
                        sync_vals[field_name] = False
                        
                # Handle Many2many fields
                elif field.type == 'many2many':
                    if value:
                        # For Many2many fields, try to get remote_ids
                        remote_ids = []
                        for record in value:
                            if hasattr(record, 'remote_id') and record.remote_id:
                                remote_ids.append(record.remote_id)
                            else:
                                remote_ids.append(record.id)
                        sync_vals[field_name] = [(6, 0, remote_ids)] if remote_ids else False
                    else:
                        sync_vals[field_name] = False
                        
                # Handle other field types
                else:
                    if hasattr(value, 'strftime'):
                        # Date/Datetime fields
                        sync_vals[field_name] = value.strftime('%Y-%m-%d %H:%M:%S') if hasattr(value, 'hour') else value.strftime('%Y-%m-%d')
                    else:
                        sync_vals[field_name] = value
                        
            except Exception as e:
                _logger.warning(f"⚠️ Skipping field {field_name} due to error: {str(e)}")
                continue
                
        _logger.info(f"🔄 Dynamic sync vals for {self._name}: {list(sync_vals.keys())}")
        return sync_vals
