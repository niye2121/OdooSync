# -*- coding: utf-8 -*-
from odoo import models, fields, api
from .sync_mixin import SyncMixin
import logging
from datetime import datetime

_logger = logging.getLogger(__name__)

class ProjectTask(models.Model, SyncMixin):
    _inherit = 'project.task'
    
    # SyncMixin provides: remote_id, last_sync, sync_source fields automatically
    
    # Add sync lock fields directly to prevent database errors
    sync_lock = fields.Boolean(default=False, copy=False, help="Prevents sync loops")
    sync_lock_time = fields.Datetime(copy=False, help="Timestamp when sync lock was set")
    
    # All sync methods (create, write, unlink, _should_sync_record, etc.) 
    # are now provided by SyncMixin automatically!

    @api.model_create_multi
    def create(self, vals_list):
        """Create project tasks with sync support."""
        # Handle both single dict and list of dicts
        if not isinstance(vals_list, list):
            vals_list = [vals_list]
        
        # Early exit if should skip sync
        if self._should_skip_create_sync(vals_list[0] if vals_list else {}):
            return super().create(vals_list)
        
        records = super().create(vals_list)
        
        # Sync the records if conditions are met
        for record in records:
            if self._should_sync_after_create(record):
                self._sync_after_create(record)
        
        return records
    
    def _should_skip_create_sync(self, vals):
        """Check if create sync should be skipped."""
        # Skip if explicitly marked to skip
        if self.env.context.get('skip_sync') and not self.env.context.get('force_sync'):
            _logger.info(f"⏭️ Skipping sync for {self._name} (skip_sync context)")
            return True
        
        # Skip if already has remote_id (came from remote sync)
        if vals.get('remote_id'):
            _logger.info(f"⏭️ Skipping sync for {self._name} (already has remote_id: {vals.get('remote_id')})")
            return True
        
        # Skip if marked as coming from remote sync
        if vals.get('sync_source') == 'remote':
            _logger.info(f"⏭️ Skipping sync for {self._name} (sync_source=remote in vals)")
            return True
        
        return False
    
    def _should_sync_after_create(self, record):
        """Check if record should be synced after creation."""
        # Skip if from sync context
        if self.env.context.get('from_sync'):
            _logger.info(f"⏭️ Skipping task sync for '{record.name}' (from_sync context)")
            return False
        
        # 🚨 BIDIRECTIONAL SYNC FIX: Only skip if this is a pure remote record with no local changes
        # Allow bidirectional sync for records that have remote_id (they should sync updates back)
        if hasattr(record, 'sync_source') and record.sync_source == 'remote' and not hasattr(record, 'remote_id'):
            _logger.info(f"⏭️ Skipping task sync for '{record.name}' (pure remote record with no remote_id)")
            return False
        
        # Skip if sync is disabled globally
        if hasattr(self.env, '_sync_disabled') and self.env._sync_disabled:
            _logger.info(f"⏭️ Sync disabled globally, skipping task '{record.name}'")
            return False
        
        # Check if there's an active sync configuration
        active_config = self.env['sync.config'].search([('active', '=', True)], limit=1)
        if not active_config:
            return False
        
        return True
    
    def _sync_after_create(self, record):
        """Sync record after creation."""
        try:
            self.SyncHelper.sync_create(self.env, record, record._prepare_sync_vals())
            # After task is synced, sync any existing timesheets
            record._sync_related_timesheets()
        except Exception as e:
            _logger.error(f"❌ Sync failed for task '{record.name}': {e}")

    def write(self, vals):
        """Update project tasks with sync support."""
        # _logger.info(f"🆕 -----------###-------Project task write: {vals}")
        res = super().write(vals)
        
        # CRITICAL: Only sync if this is NOT from a sync operation
        # This prevents bidirectional sync loops
        if self.env.context.get('from_sync') or self.env.context.get('skip_sync'):
            _logger.info(f"⏭️ Skipping sync for task update (from_sync or skip_sync context)")
            return res
        
        for rec in self:
            if self._should_sync_update(rec, vals):
                self._sync_update_record(rec, vals)
        
        # _logger.info(f"🆕 ------------------Project task write: {res}")
        return res
    
    def _should_sync_update(self, record, vals):
        """Check if record should be synced on update."""
        # Skip if from sync context
        if self.env.context.get('from_sync'):
            _logger.info(f"⏭️ Skipping task sync for '{record.name}' (from_sync context)")
            return False
        
        # 🚨 BIDIRECTIONAL SYNC FIX: Only skip if this is a pure remote record with no local changes
        # Allow bidirectional sync for records that have remote_id (they should sync updates back)
        if hasattr(record, 'sync_source') and record.sync_source == 'remote' and not hasattr(record, 'remote_id'):
            _logger.info(f"⏭️ Skipping task sync for '{record.name}' (pure remote record with no remote_id)")
            return False
        
        # Skip if sync is disabled globally
        if self._is_sync_disabled_globally():
            _logger.info(f"⏭️ Sync disabled globally, skipping task '{record.name}'")
            return False
        
        # Skip if emergency brake is triggered
        if self._is_emergency_brake_triggered(record):
            return False
        
        return True
    
    def _is_sync_disabled_globally(self):
        """Check if sync is disabled globally."""
        if not hasattr(self.env, '_sync_disabled') or not self.env._sync_disabled:
            return False
        
        # Check if the disable period has expired
        if hasattr(self.env, '_sync_disabled_until'):
            import time
            if time.time() > self.env._sync_disabled_until:
                self.env._sync_disabled = False
                delattr(self.env, '_sync_disabled_until')
                _logger.info("✅ Sync re-enabled after cooldown period")
                return False
            else:
                _logger.info(f"⏭️ Sync disabled globally due to previous failures")
                return True
        
        return True
    
    def _is_emergency_brake_triggered(self, record):
        """Check if emergency brake is triggered for this record."""
        # Only check emergency brake if we're actually going to sync
        # Skip if this is just a local write operation
        if self.env.context.get('skip_sync') or self.env.context.get('from_sync'):
            return False
            
        sync_count_key = f"_sync_count_{record._name}_{record.id}"
        sync_time_key = f"_sync_time_{record._name}_{record.id}"
        
        if hasattr(self.env, sync_count_key):
            sync_count = getattr(self.env, sync_count_key)
            sync_time = getattr(self.env, sync_time_key, None)
            
            # Reset counter if more than 5 minutes have passed
            if sync_time and (datetime.now() - sync_time).total_seconds() > 300:  # 5 minutes
                setattr(self.env, sync_count_key, 1)
                setattr(self.env, sync_time_key, datetime.now())
            elif sync_count >= 10:  # Increased to 10 to allow more legitimate syncs
                _logger.warning(f"🚨 Emergency brake: {record._name} {record.name} synced {sync_count} times - stopping")
                return True
            else:
                setattr(self.env, sync_count_key, sync_count + 1)
        else:
            setattr(self.env, sync_count_key, 1)
            setattr(self.env, sync_time_key, datetime.now())
        
        return False
    
    def manual_reset_emergency_brake(self, record):
        """Manually reset the emergency brake for a specific record."""
        try:
            sync_count_key = f"_sync_count_{record._name}_{record.id}"
            sync_time_key = f"_sync_time_{record._name}_{record.id}"
            
            if hasattr(self.env, sync_count_key):
                delattr(self.env, sync_count_key)
            if hasattr(self.env, sync_time_key):
                delattr(self.env, sync_time_key)
            
            _logger.info(f"🔓 Emergency brake reset for {record._name} {record.name}")
            return True
        except Exception as e:
            _logger.error(f"❌ Error resetting emergency brake for {record.name}: {e}")
            return False
    
    def _sync_update_record(self, record, vals):
        """Sync a single record update."""
        try:
            # Double-check emergency brake before syncing
            if self._is_emergency_brake_triggered(record):
                _logger.warning(f"🚨 Emergency brake already triggered for {record._name} {record.name} - skipping sync")
                return
            
            # Sync main record fields (excluding timesheet_ids)
            sync_vals = self._prepare_sync_vals_for_update(vals)
            if sync_vals:
                self.SyncHelper.sync_update(self.env, record, sync_vals)
            
            # Sync new timesheets if any
            self._sync_new_timesheets_if_needed(record, vals)
            
        except Exception as e:
            # Handle specific error types
            if "could not serialize access due to concurrent update" in str(e):
                _logger.warning(f"⚠️ Concurrent update during task sync for '{record.name}' - skipping: {e}")
            elif "Read timed out" in str(e):
                _logger.warning(f"⚠️ RPC timeout during task sync for '{record.name}' - skipping: {e}")
            else:
                _logger.error(f"❌ Sync update failed for task '{record.name}': {e}")
    
    def _prepare_sync_vals_for_update(self, vals):
        """Prepare sync values for update, excluding timesheet_ids."""
        return {k: v for k, v in vals.items() if k != 'timesheet_ids'}
    
    def _sync_new_timesheets_if_needed(self, record, vals):
        """Sync new timesheets if timesheet_ids was modified."""
        if 'timesheet_ids' not in vals or self.env.context.get('skip_sync'):
            return
        
        # Double-check emergency brake before syncing timesheets
        if self._is_emergency_brake_triggered(record):
            _logger.warning(f"🚨 Emergency brake triggered for {record._name} {record.name} - skipping timesheet sync")
            return
        
        # Check if this is creating new timesheets (not just updating existing ones)
        timesheet_commands = vals.get('timesheet_ids', [])
        new_timesheets = [cmd for cmd in timesheet_commands if cmd[0] == 0]  # (0, 0, {...}) = create
        
        if new_timesheets:
            _logger.info(f"🔄 New timesheets detected, syncing them individually")
            record._sync_new_timesheets(new_timesheets)

    def unlink(self):
        """Delete project tasks with sync support."""
        _logger.info(f"🆕 ------------------Project task unlink")
        
        for rec in self:
            self._sync_delete_record(rec)
        
        _logger.info(f"🆕 ------------------Project task unlink: {super().unlink()}")
        return super().unlink()
    
    def _sync_delete_record(self, record):
        """Sync delete a single record."""
        try:
            # First delete all timesheets for this task
            record._delete_related_timesheets()
            # Then delete the task itself
            self.SyncHelper.sync_delete(self.env, record)
        except Exception as e:
            _logger.error(f"❌ Sync delete failed for task '{record.name}': {e}")

    def _delete_related_timesheets(self):
        """Delete all timesheets related to this task."""
        try:
            if not self.remote_id:
                _logger.warning(f"⚠️ Task {self.id} has no remote_id, skipping timesheet deletion")
                return
            
            _logger.info(f"🗑️ Deleting timesheets for task {self.id}")
            
            # Get all timesheets for this task that have remote_id
            timesheets = self.env['account.analytic_line'].search([
                ('task_id', '=', self.id),
                ('remote_id', '!=', False)
            ])
            
            for timesheet in timesheets:
                _logger.info(f"🗑️ Deleting timesheet {timesheet.id} for task {self.id}")
                self.SyncHelper.sync_delete(self.env, timesheet)
                
        except Exception as e:
            _logger.error(f"❌ Failed to delete timesheets for task {self.id}: {str(e)}")
            # Don't raise exception to prevent transaction rollback

    def _prepare_sync_vals(self):
        """Prepare sync values for project.task."""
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
            'timesheet_ids', 'message_ids', 'activity_ids', 'message_follower_ids',
            'message_channel_ids', 'message_partner_ids', 'activity_summary',
            'activity_type_id', 'activity_date_deadline', 'activity_user_id',
            'activity_note', 'activity_state', 'message_needaction', 'message_has_error',
            'message_attachment_count', 'message_main_attachment_id', 'message_is_follower',
            'message_follower_count', 'message_partner_count', 'message_channel_count',
            'message_unread', 'message_unread_counter', 'message_needaction_counter',
            'message_has_error_counter'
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
        else:
            return value
    
    def _process_many2one_field(self, value, field_name):
        """Process many2one field value."""
        if not value:
            return False
        
        if field_name == 'partner_id':
            return self.SyncHelper._ensure_partner_exists(self.env, value)
        elif field_name == 'project_id':
            return value.remote_id if hasattr(value, 'remote_id') and value.remote_id else value.id
        elif field_name == 'stage_id':
            # Always include stage_id - the mapping will be handled by TaskSync
            return value
        elif field_name == 'parent_id':
            return value.remote_id if hasattr(value, 'remote_id') and value.remote_id else value.id
        else:
            # For other Many2one fields, try to get remote_id or use local ID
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
                # Use the improved _ensure_user_exists method
                remote_user_id = self.SyncHelper._ensure_user_exists(self.env, user)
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

    def _sync_related_timesheets(self):
        """Sync all timesheets related to this task."""
        try:
            if not self.remote_id:
                _logger.warning(f"⚠️ Task {self.id} has no remote_id, skipping timesheet sync")
                return
            
            _logger.info(f"🔄 Syncing timesheets for task {self.id} to remote task {self.remote_id}")
            
            # Get all timesheets for this task that don't have remote_id yet
            timesheets = self.env['account.analytic.line'].search([
                ('task_id', '=', self.id),
                ('remote_id', '=', False)
            ])
            
            for timesheet in timesheets:
                _logger.info(f"🔄 Syncing timesheet {timesheet.id} for task {self.id}")
                self.SyncHelper.sync_create(self.env, timesheet, timesheet._prepare_sync_vals())
                
        except Exception as e:
            _logger.error(f"❌ Failed to sync timesheets for task {self.id}: {str(e)}")

    def _sync_new_timesheets(self, new_timesheet_commands):
        """Sync only the newly created timesheets from timesheet_ids commands."""
        try:
            if not self.remote_id:
                _logger.warning(f"⚠️ Task {self.id} has no remote_id, skipping new timesheet sync")
                return
            
            _logger.info(f"🔄 Syncing {len(new_timesheet_commands)} new timesheets for task {self.id}")
            
            # Get the newly created timesheets (they should be the most recent ones)
            new_timesheets = self.env['account.analytic.line'].search([
                ('task_id', '=', self.id),
                ('remote_id', '=', False)
            ], order='id desc', limit=len(new_timesheet_commands))
            
            for timesheet in new_timesheets:
                # Only sync timesheets that have proper project and task context
                if not timesheet.project_id or not timesheet.task_id:
                    _logger.warning(f"⚠️ Skipping timesheet {timesheet.name} - missing project_id ({timesheet.project_id}) or task_id ({timesheet.task_id})")
                    continue
                
                # Skip if timesheet already has remote_id (already synced)
                if timesheet.remote_id:
                    _logger.info(f"⏭️ Skipping timesheet {timesheet.name} - already has remote_id {timesheet.remote_id}")
                    continue
                
                _logger.info(f"🔄 Syncing new timesheet {timesheet.id} ({timesheet.name}) for task {self.id}")
                # Use from_task_sync context to prevent double sync from account_analytic_line.create
                self.SyncHelper.sync_create(self.env, timesheet, timesheet._prepare_sync_vals())
                
        except Exception as e:
            _logger.error(f"❌ Failed to sync new timesheets for task {self.id}: {str(e)}")
            # Don't raise exception to prevent transaction rollback
