# -*- coding: utf-8 -*-
"""
Timesheet sync logic for Odoo sync connector.
Handles high-level sync operations for account.analytic.line model.
"""

import logging
from datetime import datetime
from .base import RPCClient
from .common import SyncCommon

_logger = logging.getLogger(__name__)


class TimesheetSync:
    """High-level sync operations for account.analytic.line model."""
    
    @staticmethod
    def sync_create(env_or_record, record, vals):
        """
        Creates the given timesheet record remotely through RPC.
        Handles both (env, record, vals) and (record, record, vals) calling styles.
        """
        # Normalize env - handle both record and Environment inputs
        if hasattr(env_or_record, '_name'):
            # It's a record, get its env
            env = env_or_record.env
        else:
            # It's an environment
            env = env_or_record
        
        # Validate sync context
        if not SyncCommon.validate_sync_context(env):
            _logger.info(f"⏭️ Skipping sync for {record._name} ID {record.id} (invalid context)")
            return None
        
        # Skip sync during Odoo startup/loading phase (unless force_sync is set)
        if not env.context.get('force_sync', False) and (env.context.get('install_mode', False) or 
            env.context.get('from_data_loading', False) or
            env.context.get('active_test', False)):
            _logger.info(f"⏭️ Skipping sync for {record._name} ID {record.id} (startup/loading phase)")
            return None
        
        # Check if sync is disabled globally
        if hasattr(env, '_sync_disabled') and env._sync_disabled:
            _logger.info(f"⏭️ Sync disabled globally, skipping {record._name} ID {record.id}")
            return None
        
        # 🚨 EMERGENCY BRAKE: Check for sync loops by counting recent sync attempts
        if not hasattr(env, '_timesheet_sync_count'):
            env._timesheet_sync_count = 0
            env._timesheet_sync_time = 0
        
        import time
        current_time = time.time()
        
        # Reset counter if more than 30 seconds have passed
        if current_time - env._timesheet_sync_time > 30:
            env._timesheet_sync_count = 0
            env._timesheet_sync_time = current_time
        
        # Increment counter
        env._timesheet_sync_count += 1
        env._timesheet_sync_time = current_time
        
        # If too many sync attempts in short time, skip sync
        if env._timesheet_sync_count > 3:
            _logger.warning(f"🚨 Emergency brake: Too many timesheet sync attempts ({env._timesheet_sync_count}) in 30 seconds - skipping sync")
            return None
        
        # Acquire sync lock to prevent concurrent operations
        lock_key = SyncCommon.get_sync_lock_key(record)
        if not SyncCommon.acquire_sync_lock(env, lock_key):
            _logger.info(f"⏭️ Sync already in progress for {record._name} ID {record.id} - skipping")
            return None
        
        try:
            # Get sync configuration from the project (not global)
            config = None
            if hasattr(record, 'project_id') and record.project_id:
                project = record.project_id
                if project.exists() and hasattr(project, 'sync_config_id') and project.sync_config_id:
                    config = project.sync_config_id
                    _logger.info(f"🔍 Using project's sync config: {config.name} for timesheet {record.name}")
                else:
                    _logger.warning(f"⚠️ Project {project.name} has no sync_config_id, falling back to global config")
            
            # Fallback to global config if project doesn't have one
            if not config:
                config = RPCClient.get_config(env)
                if config:
                    _logger.info(f"🔍 Using global sync config: {config.name} for timesheet {record.name}")
            
            if not config:
                _logger.warning(f"⚠️ No sync configuration found (neither project nor global), skipping sync for {record._name} ID {record.id}")
                return None
            
            # Check if timesheet has proper project and task context
            if not record.project_id or not record.task_id:
                _logger.warning(f"⚠️ Timesheet {record.name} missing project_id ({record.project_id}) or task_id ({record.task_id}) - skipping sync")
                return None
            
            # Prepare sync values
            if vals:
                sync_vals = TimesheetSync._prepare_sync_vals_fast(env, record, vals)
            else:
                sync_vals = TimesheetSync._prepare_sync_vals_fast(env, record)
            
            if not sync_vals:
                _logger.warning(f"⚠️ No sync values prepared for {record._name} ID {record.id}")
                return None
            
            # Preprocess sync values
            validated_vals = TimesheetSync._preprocess_sync_vals(env, record, sync_vals)
            
            # Mark record as created from remote sync
            validated_vals['sync_source'] = 'remote'
            
            # Create record remotely
            context = {'skip_sync': True, 'from_sync': True}
            timeout = 10  # Reduced timeout to prevent long waits
            
            remote_id = RPCClient.rpc_with_context(env, record._name, 'create', 
                [validated_vals], context, timeout=timeout)
            
            if remote_id:
                _logger.info(f"🚀 =============RPC Response received: {remote_id}")
                
                # Process remote ID
                if isinstance(remote_id, (list, tuple)):
                    remote_id = remote_id[0]
                
                _logger.info(f"🚀 =============Processed Remote ID: {remote_id}")
                
                # Update local record with remote_id
                mapped_vals = {
                    'remote_id': remote_id,
                    'last_sync': SyncCommon.format_date(datetime.now())
                }
                
                record.with_context(skip_sync=True).write(mapped_vals)
                
                # 🚨 CRITICAL: Only attempt bidirectional linking if we're not in a sync context
                # This prevents the infinite loop
                if not env.context.get('from_sync') and not env.context.get('skip_sync'):
                    TimesheetSync._link_timesheets_bidirectionally(env, record, remote_id)
                else:
                    _logger.info(f"⏭️ Skipping bidirectional linking due to sync context (from_sync={env.context.get('from_sync')}, skip_sync={env.context.get('skip_sync')})")
                
                _logger.info(f"✅ Created {record._name} remotely with ID {remote_id}")
                return remote_id
            
            return None
            
        except Exception as e:
            _logger.error(f"❌ Sync create failed for {record._name}: {str(e)}")
            # If it's a timeout, disable sync temporarily
            if 'timeout' in str(e).lower() or 'read timed out' in str(e).lower() or 'connection' in str(e).lower():
                _logger.warning(f"🚨 RPC timeout/connection issue detected, disabling sync for 5 minutes")
                import time
                env._sync_disabled = True
                env._sync_disabled_until = time.time() + 300  # 5 minutes
            return None
        finally:
            SyncCommon.release_sync_lock(env, lock_key)

    @staticmethod
    def sync_update(env, record, vals):
        """Update a timesheet record remotely."""
        _logger.info(f"🔍 Syncing timesheet update for {record._name} '{record.name}' with vals: {vals}")
        
        # 🚨 CRITICAL: Prevent bidirectional sync loops - CHECK FIRST!
        if env.context.get('from_sync'):
            _logger.info(f"⏭️ Skipping sync update for {record._name} '{record.name}' (from_sync context - preventing loops)")
            return None
        
        # 🚨 BIDIRECTIONAL SYNC FIX: Only skip if this is a pure remote record with no local changes
        # Allow bidirectional sync for records that have remote_id (they should sync updates back)
        if hasattr(record, 'sync_source') and record.sync_source == 'remote' and not hasattr(record, 'remote_id'):
            _logger.info(f"⏭️ Skipping sync update for {record._name} '{record.name}' (pure remote record with no remote_id)")
            return None
        
        # Check if record has remote_id
        if not hasattr(record, 'remote_id') or not record.remote_id:
            _logger.warning(f"⚠️ No remote_id for {record._name} ID {record.id} - skipping update")
            return None
        
        # Check if sync is disabled globally
        if hasattr(env, '_sync_disabled') and env._sync_disabled:
            _logger.info(f"⏭️ Sync disabled globally, skipping {record._name} ID {record.id}")
            return None
        
        try:
            # Prepare sync values
            sync_vals = TimesheetSync._prepare_sync_vals_fast(env, record, vals)
            
            if not sync_vals:
                _logger.warning(f"⚠️ No sync values prepared for {record._name} ID {record.id}")
                return None
            
            # Preprocess sync values
            validated_vals = TimesheetSync._preprocess_sync_vals(env, record, sync_vals)
            
            # Update record remotely
            context = {'skip_sync': True, 'from_sync': True}
            timeout = 10
            
            _logger.info(f"🚀 Updating {record._name} remotely (ID {record.remote_id}) with values: {list(validated_vals.keys())}")
            
            result = RPCClient.rpc_with_context(env, record._name, 'write', 
                [[record.remote_id], validated_vals], context, timeout=timeout)
            
            if result:
                _logger.info(f"✅ Updated {record._name} remotely (ID {record.remote_id})")
                return True
            else:
                _logger.warning(f"⚠️ Failed to update {record._name} remotely (ID {record.remote_id})")
                return False
                
        except Exception as e:
            _logger.error(f"❌ Sync update failed for {record._name}: {str(e)}")
            return None

    @staticmethod
    def sync_delete(env, record):
        """Delete a timesheet record remotely."""
        # Implementation for sync_delete
        pass

    @staticmethod
    def _prepare_sync_vals_fast(env, record, vals_list=None):
        """Prepare sync values efficiently for timesheets."""
        try:
            # Get remote fields for validation
            remote_fields = SyncCommon.get_remote_fields(env, record._name)
            
            # Start with the record's sync values
            if vals_list:
                sync_vals = dict(vals_list)
            else:
                sync_vals = record._prepare_sync_vals()
            
            # Remove internal fields
            skip_fields = {'remote_id', 'last_sync', 'sync_source', 'id', 'create_date', 'write_date', 'create_uid', 'write_uid'}
            sync_vals = {k: v for k, v in sync_vals.items() if k not in skip_fields}
            
            # Filter out binary fields that can't be JSON serialized
            sync_vals = SyncCommon.filter_binary_fields(sync_vals)
            
            # Filter out fields that don't exist on remote server
            if remote_fields:
                sync_vals = {k: v for k, v in sync_vals.items() if k in remote_fields}
                _logger.debug(f"⏭️ Filtered to {len(sync_vals)} fields that exist on remote server")
            
            # Handle Many2one fields - convert to remote IDs
            for field_name, value in list(sync_vals.items()):
                if value and hasattr(record, field_name):
                    field = record._fields.get(field_name)
                    if field and field.type == 'many2one':
                        # Handle case where value might be an integer ID instead of a record
                        if isinstance(value, int):
                            # If value is an integer, it's already an ID, use it directly
                            sync_vals[field_name] = value
                            continue
                        
                        # If value is a record object, process it
                        if hasattr(value, 'id'):
                            if field_name == 'project_id':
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
                            elif field_name == 'user_id':
                                # Map user_id to remote user ID
                                remote_user_id = SyncHelper._ensure_user_exists(env, value)
                                sync_vals[field_name] = remote_user_id
                            elif field_name == 'employee_id':
                                # Map employee_id to remote employee ID
                                remote_employee_id = SyncHelper._ensure_employee_exists(env, value)
                                sync_vals[field_name] = remote_employee_id
                            elif field_name == 'partner_id':
                                # Map partner_id to remote partner ID
                                remote_partner_id = SyncHelper._ensure_partner_exists(env, value)
                                sync_vals[field_name] = remote_partner_id
                            else:
                                # For other Many2one fields, try to get remote_id or use local ID
                                if hasattr(value, 'remote_id') and value.remote_id:
                                    sync_vals[field_name] = value.remote_id
                                else:
                                    sync_vals[field_name] = value.id
                        else:
                            # If value is neither int nor record, skip it
                            _logger.warning(f"⚠️ Skipping field {field_name} with unexpected value type: {type(value)}")
                            sync_vals.pop(field_name, None)
                    elif field and field.type == 'many2many':
                        # Handle Many2many fields - convert to remote IDs
                        if value:
                            remote_ids = []
                            for related_record in value:
                                if hasattr(related_record, 'remote_id') and related_record.remote_id:
                                    remote_ids.append(related_record.remote_id)
                                else:
                                    remote_ids.append(related_record.id)
                            sync_vals[field_name] = [(6, 0, remote_ids)] if remote_ids else False
            
            _logger.info(f"🔄 Dynamic sync vals for {record._name}: {list(sync_vals.keys())}")
            return sync_vals
            
        except Exception as e:
            _logger.error(f"❌ Error preparing sync vals for {record._name}: {str(e)}")
            return {}

    @staticmethod
    def _link_timesheets_bidirectionally(env, record, remote_id):
        """
        Link timesheets bidirectionally between local and remote servers.
        Updates the remote timesheet with local record metadata.
        """
        try:
            if not record or not record.exists():
                _logger.warning(f"⚠️ Cannot link timesheets - record does not exist")
                return False
            
            if not remote_id:
                _logger.warning(f"⚠️ Cannot link timesheets - no remote_id provided")
                return False
            
            # Prepare sync metadata for remote record
            remote_sync_vals = {
                'remote_id': record.id,  # Local record ID becomes remote_id on remote
                'sync_source': 'remote',  # Mark as synced from remote
                'last_sync': SyncCommon.format_date(datetime.now())
            }
            
            # Add project_id and task_id if they exist on the local record
            # Use the remote_id fields if available, otherwise skip to avoid unnecessary RPC calls
            if hasattr(record, 'project_id') and record.project_id:
                # Use the project's remote_id if available
                if hasattr(record.project_id, 'remote_id') and record.project_id.remote_id:
                    remote_sync_vals['project_id'] = record.project_id.remote_id
                    _logger.info(f"🔍 Mapping project_id: {record.project_id.id} ({record.project_id.name}) -> {record.project_id.remote_id}")
                else:
                    _logger.warning(f"⚠️ Project '{record.project_id.name}' has no remote_id, skipping project_id")
            
            if hasattr(record, 'task_id') and record.task_id:
                # Use the task's remote_id if available
                if hasattr(record.task_id, 'remote_id') and record.task_id.remote_id:
                    remote_sync_vals['task_id'] = record.task_id.remote_id
                    _logger.info(f"🔍 Mapping task_id: {record.task_id.id} ({record.task_id.name}) -> {record.task_id.remote_id}")
                else:
                    _logger.warning(f"⚠️ Task '{record.task_id.name}' has no remote_id, skipping task_id")
            
            _logger.info(f"🔍 Attempting to update remote {record._name} ID {remote_id} with sync metadata: {remote_sync_vals}")
            
            # Use a more restrictive context to prevent loops
            strict_context = {
                'skip_sync': True, 
                'from_sync': True,
                'no_sync': True,  # Additional flag to prevent any sync
                'force_sync': False  # Explicitly disable force sync
            }
            
            result = RPCClient.rpc_with_context(env, record._name, 'write', 
                [[remote_id], remote_sync_vals], strict_context, timeout=10)
            
            if result:
                _logger.info(f"✅ Successfully linked timesheets bidirectionally")
                _logger.info(f"   Local timesheet ID: {record.id} -> Remote timesheet ID: {remote_id}")
                _logger.info(f"   Remote timesheet now has remote_id: {record.id}")
                if 'project_id' in remote_sync_vals:
                    _logger.info(f"   Remote timesheet project_id: {remote_sync_vals['project_id']}")
                if 'task_id' in remote_sync_vals:
                    _logger.info(f"   Remote timesheet task_id: {remote_sync_vals['task_id']}")
                return True
            else:
                _logger.warning(f"⚠️ Failed to update remote timesheet with sync metadata")
                return False
                
        except Exception as e:
            _logger.error(f"❌ Error linking timesheets bidirectionally: {str(e)}")
            _logger.error(f"❌ Local record: {record.id if record else 'None'}")
            _logger.error(f"❌ Remote ID: {remote_id}")
            return False

    @staticmethod
    def _preprocess_sync_vals(env, record, sync_vals):
        """Preprocess sync values for remote compatibility."""
        try:
            if not sync_vals:
                return sync_vals
            
            # Get remote fields for validation
            remote_fields = SyncCommon.get_remote_fields(env, record._name)
            
            if not remote_fields:
                _logger.warning(f"⚠️ No remote field info for {record._name}, using all fields")
                return sync_vals
            
            # Filter to only include fields that exist on remote
            validated_vals = {}
            for field_name, value in sync_vals.items():
                if field_name in remote_fields:
                    validated_vals[field_name] = value
                else:
                    _logger.debug(f"ℹ️ Skipping field {field_name} (not on remote)")
            
            return validated_vals
        except Exception as e:
            _logger.error(f"❌ Failed to preprocess sync vals: {str(e)}")
            return sync_vals

    @staticmethod
    def sync_new_timesheets(env, task_record, new_timesheet_commands):
        """Sync only the newly created timesheets from timesheet_ids commands."""
        try:
            if not task_record.remote_id:
                _logger.warning(f"⚠️ Task {task_record.id} has no remote_id, skipping new timesheet sync")
                return
            
            _logger.info(f"🔄 Syncing {len(new_timesheet_commands)} new timesheets for task {task_record.id}")
            
            # Get the newly created timesheets (they should be the most recent ones)
            new_timesheets = env['account.analytic.line'].search([
                ('task_id', '=', task_record.id),
                ('remote_id', '=', False)
            ], order='id desc', limit=len(new_timesheet_commands))
            
            for timesheet in new_timesheets:
                _logger.info(f"🔄 Syncing new timesheet {timesheet.id} for task {task_record.id}")
                TimesheetSync.sync_create(env, timesheet, timesheet._prepare_sync_vals())
                
        except Exception as e:
            _logger.error(f"❌ Failed to sync new timesheets for task {task_record.id}: {str(e)}")
            # Don't raise exception to prevent transaction rollback
