# -*- coding: utf-8 -*-
"""
Project task sync logic for Odoo sync connector.
Handles high-level sync operations for project.task model.
"""

import logging
from datetime import datetime
from .base import RPCClient
from .common import SyncCommon

_logger = logging.getLogger(__name__)


class TaskSync:
    """High-level sync operations for project.task model."""
    
    # Class-level cache for stage lookups to avoid repeated RPC calls
    _stage_cache = {}
    
    # Class-level sync throttling to prevent concurrent operations
    _sync_locks = {}
    _sync_throttle = {}
    
    @staticmethod
    def _get_cached_stage_id(env, stage_name, project_id=None):
        """Get stage ID from cache or RPC call."""
        cache_key = f"{stage_name}_{project_id or 'global'}"
        
        # Check cache first
        if cache_key in TaskSync._stage_cache:
            cached_result = TaskSync._stage_cache[cache_key]
            _logger.info(f"🚀 Using cached stage '{stage_name}' -> ID {cached_result}")
            return cached_result
        
        # Not in cache, make RPC call
        try:
            if project_id:
                domain = [('name', '=', stage_name), ('project_ids', 'in', [project_id])]
                _logger.info(f"🔍 Searching for stage '{stage_name}' in project {project_id}")
            else:
                domain = [('name', '=', stage_name)]
                _logger.info(f"🔍 Searching for stage '{stage_name}' globally")
            
            remote_stages = RPCClient.rpc(env, 'project.task.type', 'search_read', 
                [domain, ['id', 'name', 'project_ids']], 10)
            
            if remote_stages:
                stage_id = remote_stages[0]['id']
                # Cache the result
                TaskSync._stage_cache[cache_key] = stage_id
                _logger.info(f"✅ Found and cached stage '{stage_name}' -> ID {stage_id}")
                return stage_id
            else:
                _logger.warning(f"⚠️ Stage '{stage_name}' not found on remote server")
                return None
                
        except Exception as e:
            _logger.error(f"❌ Error looking up stage '{stage_name}': {str(e)}")
            return None
    
    @staticmethod
    def _throttle_sync(env, record):
        """Throttle sync operations to prevent concurrent requests for the same record."""
        import time
        import threading
        
        record_key = f"{record._name}_{record.id}"
        current_time = time.time()
        
        # Check if this record is already being synced
        if record_key in TaskSync._sync_locks:
            lock_time = TaskSync._sync_locks[record_key]
            if current_time - lock_time < 3:  # Reduced from 5 to 3 second lock
                _logger.warning(f"🚫 Sync throttled for {record._name} ID {record.id} - already syncing")
                return False
        
        # Check throttle rate (max 1 sync per 1 second per record)
        if record_key in TaskSync._sync_throttle:
            last_sync = TaskSync._sync_throttle[record_key]
            if current_time - last_sync < 1:  # Reduced from 2 to 1 second throttle
                _logger.warning(f"🚫 Sync throttled for {record._name} ID {record.id} - too frequent")
                return False
        
        # Set lock and throttle
        TaskSync._sync_locks[record_key] = current_time
        TaskSync._sync_throttle[record_key] = current_time
        
        # Clean up old locks (older than 5 seconds)
        for key, lock_time in list(TaskSync._sync_locks.items()):
            if current_time - lock_time > 5:
                del TaskSync._sync_locks[key]
        
        return True
    
    @staticmethod
    def sync_create(env_or_record, record, vals):
        """
        Creates the given task record remotely through RPC.
        Handles both (env, record, vals) and (record, record, vals) calling styles.
        """
        # Normalize env - handle both record and Environment inputs
        if hasattr(env_or_record, '_name'):
            # It's a record, get its env
            env = env_or_record.env
        else:
            # It's an environment
            env = env_or_record
        
        # 🚨 CRITICAL: Prevent bidirectional sync loops - CHECK FIRST!
        if env.context.get('from_sync'):
            _logger.info(f"⏭️ Skipping sync for {record._name} '{record.name}' (from_sync context - preventing loops)")
            return None
        
        # 🚨 CRITICAL: Check if record already has remote_id - if so, call sync_update instead
        if hasattr(record, 'remote_id') and record.remote_id:
            _logger.info(f"🔄 Record {record._name} ID {record.id} already has remote_id {record.remote_id} - calling sync_update instead")
            return TaskSync.sync_update(env, record, vals)
        
        # 🚨 BIDIRECTIONAL SYNC FIX: Only skip if this is a pure remote record with no local changes
        # Allow bidirectional sync for records that have remote_id (they should sync updates back)
        if hasattr(record, 'sync_source') and record.sync_source == 'remote' and not hasattr(record, 'remote_id'):
            _logger.info(f"⏭️ Skipping sync for {record._name} '{record.name}' (pure remote record with no remote_id)")
            return None
        
        # Check if sync is disabled globally due to previous failures
        if hasattr(env, '_sync_disabled') and env._sync_disabled:
            # Check if the disable period has expired
            if hasattr(env, '_sync_disabled_until'):
                import time
                if time.time() > env._sync_disabled_until:
                    env._sync_disabled = False
                    delattr(env, '_sync_disabled_until')
                    _logger.info("✅ Sync re-enabled after cooldown period")
                else:
                    _logger.info(f"⏭️ Sync disabled globally due to previous failures, skipping {record._name} ID {record.id}")
                    return None
            else:
                _logger.info(f"⏭️ Sync disabled globally, skipping {record._name} ID {record.id}")
                return None
        
        # Validate sync context
        if not SyncCommon.validate_sync_context(env):
            _logger.info(f"⏭️ Skipping sync for {record._name} ID {record.id} (invalid context)")
            return None
        
        # Skip sync during Odoo startup/loading phase (unless force_sync is set)
        if not env.context.get('force_sync', False) and (env.context.get('install_mode', False) or 
            env.context.get('from_data_loading', False)):
            _logger.info(f"⏭️ Skipping sync for {record._name} ID {record.id} (startup/loading phase)")
            return None
        
        # 🚨 EMERGENCY BRAKE: Prevent sync loops (increased threshold to 5)
        sync_count_key = f"_sync_count_{record._name}_{record.id}"
        sync_time_key = f"_sync_time_{record._name}_{record.id}"
        
        if hasattr(env, sync_count_key):
            sync_count = getattr(env, sync_count_key)
            sync_time = getattr(env, sync_time_key, None)
            
            # Reset counter if more than 5 minutes have passed
            if sync_time and (datetime.now() - sync_time).total_seconds() > 300:  # 5 minutes
                setattr(env, sync_count_key, 1)
                setattr(env, sync_time_key, datetime.now())
            elif sync_count >= 5:  # Increased from 3 to 5
                _logger.warning(f"🚨 Emergency brake: {record._name} {record.name} has been synced {sync_count} times - stopping sync to prevent loop")
                return None
            else:
                setattr(env, sync_count_key, sync_count + 1)
        else:
            setattr(env, sync_count_key, 1)
            setattr(env, sync_time_key, datetime.now())
        
        # Check if sync is disabled globally
        if hasattr(env, '_sync_disabled') and env._sync_disabled:
            _logger.info(f"⏭️ Sync disabled globally, skipping {record._name} ID {record.id}")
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
                    _logger.info(f"🔍 Using project's sync config: {config.name} for task {record.name}")
                else:
                    _logger.warning(f"⚠️ Project {project.name} has no sync_config_id, falling back to global config")
            
            # Fallback to global config if project doesn't have one
            if not config:
                config = RPCClient.get_config(env)
                if config:
                    _logger.info(f"🔍 Using global sync config: {config.name} for task {record.name}")
            
            if not config:
                _logger.warning(f"⚠️ No sync configuration found (neither project nor global), skipping sync for {record._name} ID {record.id}")
                return None
            
            # Prepare sync values
            if vals:
                sync_vals = TaskSync._prepare_sync_vals_fast(env, record, vals)
            else:
                sync_vals = TaskSync._prepare_sync_vals_fast(env, record)
            
            if not sync_vals:
                _logger.warning(f"⚠️ No sync values prepared for {record._name} ID {record.id}")
                return None
            
            # Preprocess sync values
            validated_vals = TaskSync._preprocess_sync_vals(env, record, sync_vals)
            
            # Mark record as created from remote sync
            validated_vals['sync_source'] = 'remote'
            
            # Auto-inject project_id for project.task if missing
            project_id_val = validated_vals.get('project_id')
            if not project_id_val:
                _logger.warning(f"⚙️ Injecting missing project_id inside sync_create() for {record._name} ID {record.id}")
                if hasattr(record, 'project_id') and record.project_id:
                    project = record.project_id
                    if project.exists():
                        remote_id = project.remote_id or project.id
                        validated_vals['project_id'] = remote_id
                        _logger.info(f"✅ Injected project_id [{remote_id}] from record for {record._name} ID {record.id}")
                    stage_remote = record.stage_id.remote_id
                    if stage_remote:
                        validated_vals['stage_id'] = stage_remote
            
            # Create record remotely
            context = {'skip_sync': True, 'from_sync': True}
            timeout = 10
            
            _logger.info(f"🚀 Creating {record._name} remotely with values: {list(validated_vals.keys())}")
            _logger.info(f"🔍 RPC context: {context}, timeout: {timeout}")
            _logger.info(f"🔍 Validated vals: {validated_vals}")
            
            try:
                remote_id = RPCClient.rpc_with_context(env, record._name, 'create', 
                    [validated_vals], context, timeout=timeout)
            except Exception as e:
                error_msg = str(e)
                _logger.error(f"❌ RPC create failed: {error_msg}")
                
                # If it's a ValidationError related to user_ids, try without user_ids
                if "ValidationError" in error_msg and "user_id" in error_msg.lower():
                    _logger.warning(f"⚠️ User assignment failed, retrying without user_ids...")
                    # Remove user_ids and try again
                    retry_vals = validated_vals.copy()
                    retry_vals.pop('user_ids', None)
                    _logger.info(f"🔄 Retrying create without user_ids: {list(retry_vals.keys())}")
                    
                    try:
                        remote_id = RPCClient.rpc_with_context(env, record._name, 'create', 
                            [retry_vals], context, timeout=timeout)
                        _logger.info(f"✅ Task created successfully without user assignment")
                    except Exception as retry_error:
                        _logger.error(f"❌ Retry also failed: {str(retry_error)}")
                        return None
                else:
                    return None
            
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
                    TaskSync._link_tasks_bidirectionally(env, record, remote_id)
                    # After bidirectional linking, update local task with remote stage and project IDs
                    # Use the validated_vals we already have instead of making RPC calls
                    TaskSync._update_local_task_with_remote_ids(env, record, remote_id, validated_vals)
                else:
                    _logger.info(f"⏭️ Skipping bidirectional linking due to sync context (from_sync={env.context.get('from_sync')}, skip_sync={env.context.get('skip_sync')})")
                
                _logger.info(f"✅ Created {record._name} remotely with ID {remote_id}")
                return remote_id
            
            return None
            
        except Exception as e:
            _logger.error(f"❌ Sync create failed for {record._name}: {str(e)}")
            
            # If it's a timeout error, disable sync temporarily to prevent server overload
            if "timeout" in str(e).lower() or "read timed out" in str(e).lower():
                _logger.warning(f"🚨 RPC timeout detected - disabling sync temporarily to prevent server overload")
                env._sync_disabled = True
                import time
                env._sync_disabled_until = time.time() + 300  # Disable for 5 minutes
            
            return None
        finally:
            SyncCommon.release_sync_lock(env, lock_key)

    @staticmethod
    def sync_update(env, record, vals):
            # _logger.info(f"🔍 Syncing update for {record._name} '{record.name}' with vals: {vals}")
        """Update a task record remotely."""
        
        # 🚫 SYNC THROTTLING: Prevent concurrent sync operations
        if not TaskSync._throttle_sync(env, record):
            return None
        
        # 🚨 CRITICAL: Prevent bidirectional sync loops - CHECK FIRST!
        if env.context.get('from_sync'):
            _logger.info(f"⏭️ Skipping sync update for {record._name} '{record.name}' (from_sync context - preventing loops)")
            return None
        
        # 🚨 BIDIRECTIONAL SYNC FIX: Only skip if this is a pure remote record with no local changes
        # Allow bidirectional sync for records that have remote_id (they should sync updates back)
        if hasattr(record, 'sync_source') and record.sync_source == 'remote' and not hasattr(record, 'remote_id'):
            _logger.info(f"⏭️ Skipping sync update for {record._name} '{record.name}' (pure remote record with no remote_id)")
            return None
        
        # Check if sync is disabled globally due to previous failures
        if hasattr(env, '_sync_disabled') and env._sync_disabled:
            # Check if the disable period has expired
            if hasattr(env, '_sync_disabled_until'):
                import time
                if time.time() > env._sync_disabled_until:
                    env._sync_disabled = False
                    delattr(env, '_sync_disabled_until')
                    _logger.info("✅ Sync re-enabled after cooldown period")
                else:
                    _logger.info(f"⏭️ Sync disabled globally due to previous failures, skipping {record._name} ID {record.id}")
                    return None
            else:
                _logger.info(f"⏭️ Sync disabled globally, skipping {record._name} ID {record.id}")
                return None
        
        # 🚨 EMERGENCY BRAKE: Prevent sync loops (increased threshold to 5)
        sync_count_key = f"_sync_count_{record._name}_{record.id}"
        sync_time_key = f"_sync_time_{record._name}_{record.id}"
        
        if hasattr(env, sync_count_key):
            sync_count = getattr(env, sync_count_key)
            sync_time = getattr(env, sync_time_key, None)
            
            # Reset counter if more than 5 minutes have passed
            if sync_time and (datetime.now() - sync_time).total_seconds() > 300:  # 5 minutes
                setattr(env, sync_count_key, 1)
                setattr(env, sync_time_key, datetime.now())
            elif sync_count >= 5:  # Increased from 3 to 5
                _logger.warning(f"🚨 Emergency brake: {record._name} {record.name} has been synced {sync_count} times - stopping sync to prevent loop")
                return None
            else:
                setattr(env, sync_count_key, sync_count + 1)
        else:
            setattr(env, sync_count_key, 1)
            setattr(env, sync_time_key, datetime.now())
        
        if not record.remote_id:
            _logger.warning(f"⚠️ No remote_id for {record._name} ID {record.id} - skipping update")
            return None
        
        try:
            # Get sync configuration from the project (not global)
            config = None
            if hasattr(record, 'project_id') and record.project_id:
                project = record.project_id
                if project.exists() and hasattr(project, 'sync_config_id') and project.sync_config_id:
                    config = project.sync_config_id
                else:
                    config = RPCClient.get_config(env)
            else:
                config = RPCClient.get_config(env)
            
            if not config:
                _logger.warning(f"⚠️ No sync configuration found, skipping update for {record._name} ID {record.id}")
                return None
            
            # Prepare sync values
            sync_vals = TaskSync._prepare_sync_vals_fast(env, record, vals)
            _logger.info(f"🔍---------------------------- Prepared sync vals: {sync_vals}")
            if not sync_vals:
                _logger.warning(f"⚠️ No sync values prepared for {record._name} ID {record.id}")
                return None
            
            # Preprocess sync values
            validated_vals = TaskSync._preprocess_sync_vals(env, record, sync_vals)
            _logger.info(f"🔍---------------------------- Preprocessed sync vals: {validated_vals}")
            # Update record remotely
            context = {'skip_sync': True, 'from_sync': True}
            timeout = 10
            
            result = RPCClient.rpc_with_context(env, record._name, 'write', 
                [[record.remote_id], validated_vals], context, timeout=timeout)
            _logger.info(f"🔍---------------------------- RPC result: {result}")
            if result:
                # Update local sync timestamp
                record.with_context(skip_sync=True).write({
                    'last_sync': SyncCommon.format_date(datetime.now())
                })
                _logger.info(f"✅ Updated {record._name} remotely (ID {record.remote_id})")
                return result
            
            return None
            
        except Exception as e:
            _logger.error(f"❌ Sync update failed for {record._name}: {str(e)}")
            # If it's a timeout, disable sync temporarily
            if 'timeout' in str(e).lower() or 'read timed out' in str(e).lower():
                _logger.warning(f"🚨 RPC timeout detected, disabling sync for 5 minutes")
                import time
                env._sync_disabled = True
                env._sync_disabled_until = time.time() + 300 # 5 minutes
            return None

    @staticmethod
    def sync_delete(env, record):
        """Delete a task record remotely."""
        if not record.remote_id:
            _logger.warning(f"⚠️ No remote_id for {record._name} ID {record.id} - skipping delete")
            return None
        
        try:
            # Get sync configuration
            config = RPCClient.get_config(env)
            if not config:
                _logger.warning(f"⚠️ No sync configuration found, skipping delete for {record._name} ID {record.id}")
                return None
            
            # Delete record remotely
            context = {'skip_sync': True, 'from_sync': True}
            timeout = 10
            
            result = RPCClient.rpc_with_context(env, record._name, 'unlink', 
                [[record.remote_id]], context, timeout=timeout)
            
            if result:
                _logger.info(f"✅ Deleted {record._name} remotely (ID {record.remote_id})")
                return result
            
            return None
            
        except Exception as e:
            _logger.error(f"❌ Sync delete failed for {record._name}: {str(e)}")
            return None

    @staticmethod
    def _prepare_sync_vals_fast(env, record, vals_list=None):
        """Prepare sync values efficiently for tasks using dynamic field filtering."""
        import logging
        _logger = logging.getLogger(__name__)
        try:
            # Get remote fields for validation
            remote_fields = SyncCommon.get_remote_fields(env, record._name)
            
            # Start with the record's sync values
            if vals_list:
                sync_vals = dict(vals_list)
            else:
                sync_vals = record._prepare_sync_vals()
            
            # 🚨 CRITICAL: Always include stage_id if the task has one
            if hasattr(record, 'stage_id') and record.stage_id:
                sync_vals['stage_id'] = record.stage_id
                _logger.info(f"🔍 Added stage_id '{record.stage_id.name}' to sync values")
            
            # Remove internal fields
            skip_fields = {'remote_id', 'last_sync', 'sync_source', 'id', 'create_date', 'write_date', 'create_uid', 'write_uid'}
            sync_vals = {k: v for k, v in sync_vals.items() if k not in skip_fields}
            

            # Process datetime fields - convert to string format for JSON serialization
            for field_name, value in list(sync_vals.items()):
                if value and hasattr(record, field_name):
                    field = record._fields.get(field_name)
                    if field and field.type in ('datetime', 'date'):
                        if hasattr(value, 'strftime'):
                            if field.type == 'datetime':
                                sync_vals[field_name] = value.strftime('%Y-%m-%d %H:%M:%S')
                            else:  # date
                                sync_vals[field_name] = value.strftime('%Y-%m-%d')
                        else:
                            sync_vals[field_name] = str(value) if value else False
            
            # Filter out binary fields that can't be JSON serialized
            sync_vals = SyncCommon.filter_binary_fields(sync_vals)
            
            # Filter out fields that don't exist on remote server
            if remote_fields:
                sync_vals = {k: v for k, v in sync_vals.items() if k in remote_fields}
                _logger.debug(f"⏭️ Filtered to {len(sync_vals)} fields that exist on remote server")
                
                # Debug: Check if user_ids was filtered out
                if 'user_ids' not in sync_vals and 'user_ids' in record._prepare_sync_vals():
                    _logger.warning(f"⚠️ user_ids was filtered out - not in remote fields: {remote_fields.get('user_ids', 'NOT FOUND')}")
                    # Force include user_ids even if it's not in remote fields (it should be there)
                    if 'user_ids' in record._prepare_sync_vals():
                        sync_vals['user_ids'] = record._prepare_sync_vals()['user_ids']
                        _logger.info(f"✅ Force included user_ids: {sync_vals['user_ids']}")
                elif 'user_ids' in sync_vals:
                    _logger.info(f"✅ user_ids passed remote field filter")
            
            # Handle Many2one fields - convert to remote IDs
            for field_name, value in list(sync_vals.items()):
                if value and hasattr(record, field_name):
                    field = record._fields.get(field_name)
                    if field and field.type == 'many2one':
                        if field_name == 'stage_id':
                            # Special handling for stage_id - find remote stage by name and project
                            remote_stage_id = TaskSync._ensure_stage_exists(env, value, record)
                            if remote_stage_id:
                                sync_vals[field_name] = remote_stage_id
                                _logger.info(f"✅ Mapped stage '{value.name}' to remote ID {remote_stage_id}")
                            else:
                                _logger.warning(f"⚠️ Could not find remote stage for '{value.name}', skipping stage_id")
                                sync_vals.pop(field_name, None)  # Remove stage_id if can't map
                        elif isinstance(value, int):
                            # Handle integer ID - browse the record first
                            related_record = env[field.comodel_name].browse(value)
                            if related_record.exists():
                                if hasattr(related_record, 'remote_id') and related_record.remote_id:
                                    sync_vals[field_name] = related_record.remote_id
                                    _logger.info(f"✅ Mapped {field_name} ID {value} to remote ID {related_record.remote_id}")
                                else:
                                    # For parent_id, we need to ensure the parent task exists on remote
                                    if field_name == 'parent_id':
                                        _logger.info(f"🔄 Parent task ID {value} has no remote_id, ensuring it exists on remote...")
                                        remote_parent_id = TaskSync.sync_create(env, related_record, {})
                                        if remote_parent_id:
                                            sync_vals[field_name] = remote_parent_id
                                            _logger.info(f"✅ Created parent task on remote with ID {remote_parent_id}")
                                        else:
                                            _logger.warning(f"⚠️ Could not create parent task on remote, skipping parent_id")
                                            sync_vals.pop(field_name, None)
                                    else:
                                        # For other fields, use local ID as fallback
                                        sync_vals[field_name] = value
                                        _logger.info(f"⚠️ Using local ID {value} for {field_name} (no remote_id)")
                            else:
                                _logger.warning(f"⚠️ {field_name} record with ID {value} does not exist, skipping")
                                sync_vals.pop(field_name, None)
                        elif hasattr(value, 'remote_id') and value.remote_id:
                            sync_vals[field_name] = value.remote_id
                        else:
                            # For fields without remote_id, use local ID as fallback
                            sync_vals[field_name] = value.id
                    elif field and field.type == 'many2many':
                        # Handle Many2many fields - convert to remote IDs
                        if value:
                            remote_ids = []
                            # _logger.info(f"🔍 Processing Many2many field {field_name}: {type(value)} - {value}")
                            
                            # Handle different types of Many2many values
                            if isinstance(value, (list, tuple)):
                                # If it's a list/tuple, it might be ORM commands or IDs
                                for item in value:
                                    if isinstance(item, (list, tuple)) and len(item) >= 3:
                                        # ORM command like (6, 0, [1, 2, 3])
                                        if item[0] == 6:  # Replace command
                                            for record_id in item[2]:
                                                # For user_ids, use res.users instead of the relation table
                                                if field_name == 'user_ids':
                                                    related_record = env['res.users'].browse(record_id)
                                                elif field_name == 'tag_ids':
                                                    related_record = env['project.tags'].browse(record_id)
                                                else:
                                                    related_record = env[field.relation].browse(record_id)
                                                
                                                if related_record.exists():
                                                    if field_name == 'user_ids':
                                                        # _logger.info(f"🔍 Processing user '{related_record.name}' (ID: {related_record.id}) - remote_id: {getattr(related_record, 'remote_id', 'None')}")
                                                        remote_user_id = TaskSync._ensure_user_exists(env, related_record)
                                                        if remote_user_id:
                                                            remote_ids.append(remote_user_id)
                                                            _logger.info(f"✅ Mapped user '{related_record.name}' to remote ID {remote_user_id}")
                                                        else:
                                                            _logger.warning(f"⚠️ Could not map user '{related_record.name}', skipping")
                                                            # Don't add to remote_ids - this will cause the field to be skipped
                                                    elif field_name == 'tag_ids':
                                                        _logger.info(f"🔍 Processing tag '{related_record.name}' (ID: {related_record.id}) - remote_id: {getattr(related_record, 'remote_id', 'None')}")
                                                        if hasattr(related_record, 'remote_id') and related_record.remote_id:
                                                            remote_ids.append(related_record.remote_id)
                                                            _logger.info(f"✅ Mapped tag '{related_record.name}' to remote ID {related_record.remote_id}")
                                                        else:
                                                            # Ensure tag exists on remote side
                                                            _logger.info(f"🔄 Tag '{related_record.name}' has no remote_id, creating on remote side...")
                                                            from .project_tags_sync import ProjectTagsSync
                                                            remote_tag_id = ProjectTagsSync.sync_create(env, related_record, {})
                                                            if remote_tag_id:
                                                                remote_ids.append(remote_tag_id)
                                                                _logger.info(f"✅ Created and mapped tag '{related_record.name}' to remote ID {remote_tag_id}")
                                                            else:
                                                                _logger.warning(f"⚠️ Could not create tag '{related_record.name}' on remote, skipping")
                                                    else:
                                                        if hasattr(related_record, 'remote_id') and related_record.remote_id:
                                                            remote_ids.append(related_record.remote_id)
                                                        else:
                                                            remote_ids.append(related_record.id)
                                    elif item[0] == 4:  # (4, id) - link existing record
                                        related_id = item[1]
                                        _logger.info(f"🔍 Processing ORM command (4, {related_id}) for field {field_name}")
                                        # For user_ids, use res.users instead of the relation table
                                        if field_name == 'user_ids':
                                            related_record = env['res.users'].browse(related_id)
                                        elif field_name == 'tag_ids':
                                            related_record = env['project.tags'].browse(related_id)
                                        else:
                                            related_record = env[field.relation].browse(related_id)
                                        
                                        if related_record.exists():
                                            if field_name == 'user_ids':
                                                _logger.info(f"🔍 Processing user '{related_record.name}' (ID: {related_record.id}) - remote_id: {getattr(related_record, 'remote_id', 'None')}")
                                                _logger.info(f"🔍 User details: Login: '{related_record.login}', Email: '{getattr(related_record, 'email', 'None')}'")
                                                remote_user_id = TaskSync._ensure_user_exists(env, related_record)
                                                if remote_user_id:
                                                    remote_ids.append(remote_user_id)
                                                    _logger.info(f"✅ Mapped user '{related_record.name}' (local ID {related_record.id}) to remote ID {remote_user_id}")
                                                else:
                                                    _logger.warning(f"⚠️ Could not map user '{related_record.name}', skipping")
                                                    # Don't add to remote_ids - this will cause the field to be skipped
                                            elif field_name == 'tag_ids':
                                                _logger.info(f"🔍 Processing tag '{related_record.name}' (ID: {related_record.id}) - remote_id: {getattr(related_record, 'remote_id', 'None')}")
                                                # Refresh the record to ensure we have the latest data
                                                # Tag already has remote_id, no need to refresh
                                                if hasattr(related_record, 'remote_id') and related_record.remote_id:
                                                    remote_ids.append(related_record.remote_id)
                                                    _logger.info(f"✅ Mapped tag '{related_record.name}' to remote ID {related_record.remote_id}")
                                                else:
                                                    # Ensure tag exists on remote side
                                                    _logger.info(f"🔄 Tag '{related_record.name}' has no remote_id, creating on remote side...")
                                                    from .project_tags_sync import ProjectTagsSync
                                                    remote_tag_id = ProjectTagsSync.sync_create(env, related_record, {})
                                                    if remote_tag_id:
                                                        remote_ids.append(remote_tag_id)
                                                        _logger.info(f"✅ Created and mapped tag '{related_record.name}' to remote ID {remote_tag_id}")
                                                    else:
                                                        _logger.warning(f"⚠️ Could not create tag '{related_record.name}' on remote, skipping")
                                            else:
                                                if hasattr(related_record, 'remote_id') and related_record.remote_id:
                                                    remote_ids.append(related_record.remote_id)
                                                else:
                                                    remote_ids.append(related_record.id)
                                    elif isinstance(item, int):
                                        # Direct ID
                                        # For user_ids, use res.users instead of the relation table
                                        if field_name == 'user_ids':
                                            related_record = env['res.users'].browse(item)
                                        elif field_name == 'tag_ids':
                                            related_record = env['project.tags'].browse(item)
                                        else:
                                            related_record = env[field.relation].browse(item)
                                        
                                        if related_record.exists():
                                            if field_name == 'user_ids':
                                                remote_user_id = TaskSync._ensure_user_exists(env, related_record)
                                                if remote_user_id:
                                                    remote_ids.append(remote_user_id)
                                                    _logger.info(f"✅ Mapped user '{related_record.name}' to remote ID {remote_user_id}")
                                            elif field_name == 'tag_ids':
                                                _logger.info(f"🔍 Processing tag '{related_record.name}' (ID: {related_record.id}) - remote_id: {getattr(related_record, 'remote_id', 'None')}")
                                                # Refresh the record to ensure we have the latest data
                                                # Tag already has remote_id, no need to refresh
                                                if hasattr(related_record, 'remote_id') and related_record.remote_id:
                                                    remote_ids.append(related_record.remote_id)
                                                    _logger.info(f"✅ Mapped tag '{related_record.name}' to remote ID {related_record.remote_id}")
                                                else:
                                                    # Ensure tag exists on remote side
                                                    _logger.info(f"🔄 Tag '{related_record.name}' has no remote_id, creating on remote side...")
                                                    from .project_tags_sync import ProjectTagsSync
                                                    remote_tag_id = ProjectTagsSync.sync_create(env, related_record, {})
                                                    if remote_tag_id:
                                                        remote_ids.append(remote_tag_id)
                                                        _logger.info(f"✅ Created and mapped tag '{related_record.name}' to remote ID {remote_tag_id}")
                                                    else:
                                                        _logger.warning(f"⚠️ Could not create tag '{related_record.name}' on remote, skipping")
                                            else:
                                                if hasattr(related_record, 'remote_id') and related_record.remote_id:
                                                    remote_ids.append(related_record.remote_id)
                                                else:
                                                    remote_ids.append(related_record.id)
                            else:
                                # It's a recordset, iterate normally
                                for related_record in value:
                                    if field_name == 'user_ids':
                                        # Special handling for user_ids - use _ensure_user_exists
                                        remote_user_id = TaskSync._ensure_user_exists(env, related_record)
                                        if remote_user_id:
                                            remote_ids.append(remote_user_id)
                                            _logger.info(f"✅ Mapped user '{related_record.name}' to remote ID {remote_user_id}")
                                        else:
                                            _logger.warning(f"⚠️ Could not map user '{related_record.name}', skipping")
                                            # Don't add to remote_ids - this will cause the field to be skipped
                                    elif field_name == 'tag_ids':
                                        # Special handling for tag_ids - ensure tag exists on remote
                                        _logger.info(f"🔍 Processing tag '{related_record.name}' (ID: {related_record.id}) - remote_id: {getattr(related_record, 'remote_id', 'None')}")
                                        if hasattr(related_record, 'remote_id') and related_record.remote_id:
                                            remote_ids.append(related_record.remote_id)
                                            _logger.info(f"✅ Mapped tag '{related_record.name}' to remote ID {related_record.remote_id}")
                                        else:
                                            # Ensure tag exists on remote side
                                            _logger.info(f"🔄 Tag '{related_record.name}' has no remote_id, creating on remote side...")
                                            from .project_tags_sync import ProjectTagsSync
                                            remote_tag_id = ProjectTagsSync.sync_create(env, related_record, {})
                                            if remote_tag_id:
                                                remote_ids.append(remote_tag_id)
                                                _logger.info(f"✅ Created and mapped tag '{related_record.name}' to remote ID {remote_tag_id}")
                                            else:
                                                _logger.warning(f"⚠️ Could not create tag '{related_record.name}' on remote, skipping")
                                    elif hasattr(related_record, 'remote_id') and related_record.remote_id:
                                        remote_ids.append(related_record.remote_id)
                                    else:
                                        remote_ids.append(related_record.id)
                            
                            if remote_ids:
                                # For user_ids, use append commands (4, id) instead of replace (6, 0, [ids])
                                # This preserves existing assignees and only adds new ones
                                if field_name == 'user_ids':
                                    sync_vals[field_name] = [(4, user_id) for user_id in remote_ids]
                                    _logger.info(f"🔍 Final {field_name} sync value (append mode): {sync_vals[field_name]}")
                                else:
                                    # For other Many2many fields like tag_ids, use replace command
                                    sync_vals[field_name] = [(6, 0, remote_ids)]
                                    _logger.info(f"🔍 Final {field_name} sync value (replace mode): {sync_vals[field_name]}")
                            else:
                                # Don't include the field if we can't process it - this preserves existing values
                                _logger.warning(f"⚠️ Skipping {field_name} - no remote IDs found, preserving existing values")
            
            _logger.info(f"🔄 Dynamic sync vals for {record._name}: {list(sync_vals.keys())}")
            
            # Debug: Log user_ids specifically
            if 'user_ids' in sync_vals:
                _logger.info(f"🔍 User IDs being synced: {sync_vals['user_ids']}")
            else:
                _logger.info(f"🔍 No user_ids found in sync_vals for {record._name}")
                # If no user_ids in sync_vals but record has user_ids, process them properly
                if hasattr(record, 'user_ids') and record.user_ids:
                    # _logger.info(f"🔍 Processing current user_ids from record: {record.user_ids.ids}")
                    # Process user_ids through the Many2many field logic
                    remote_user_ids = []
                    for user in record.user_ids:
                        # _logger.info(f"🔍 Processing user '{user.name}' (ID: {user.id}) - remote_id: {getattr(user, 'remote_id', 'None')}")
                        # _logger.info(f"🔍 User details: Login: '{user.login}', Email: '{getattr(user, 'email', 'None')}'")
                        remote_user_id = TaskSync._ensure_user_exists(env, user)
                        if remote_user_id:
                            remote_user_ids.append(remote_user_id)
                            _logger.info(f"✅ Mapped user '{user.name}' (local ID {user.id}) to remote ID {remote_user_id}")
                        else:
                            _logger.warning(f"⚠️ Could not map user '{user.name}', skipping")
                    
                    if remote_user_ids:
                        sync_vals['user_ids'] = [(6, 0, remote_user_ids)]
                        _logger.info(f"✅ Added mapped user_ids to sync_vals: {sync_vals['user_ids']}")
                    else:
                        _logger.warning(f"⚠️ No users could be mapped, skipping user_ids")
                        # Ensure user_ids is not in sync_vals if mapping failed
                        sync_vals.pop('user_ids', None)
            
            # Debug: Log stage_id specifically
            if 'stage_id' in sync_vals:
                _logger.info(f"🔍 Stage ID being synced: {sync_vals['stage_id']}")
            else:
                _logger.info(f"🔍 No stage_id found in sync_vals for {record._name}")
            
            # Debug: Log project_id specifically
            if 'project_id' in sync_vals:
                _logger.info(f"🔍 Project ID being synced: {sync_vals['project_id']}")
            else:
                _logger.info(f"🔍 No project_id found in sync_vals for {record._name}")
            


            return sync_vals
            
        except Exception as e:
            _logger.error(f"❌ Error preparing sync vals for {record._name}: {str(e)}")
            return {}

    @staticmethod
    def _link_tasks_bidirectionally(env, record, remote_id):
        """
        Link tasks bidirectionally between local and remote servers.
        Updates the remote task with local record metadata.
        """
        try:
            if not record or not record.exists():
                _logger.warning(f"⚠️ Cannot link tasks - record does not exist")
                return False
            
            if not remote_id:
                _logger.warning(f"⚠️ Cannot link tasks - no remote_id provided")
                return False
            
            # Prepare sync metadata for remote record
            remote_sync_vals = {
                'remote_id': record.id,  # Local record ID becomes remote_id on remote
                'sync_source': 'remote',  # Mark as synced from remote
                'last_sync': SyncCommon.format_date(datetime.now())
            }
            
            # Add project_id if it exists on the local record
            if hasattr(record, 'project_id') and record.project_id:
                # Use the project's remote_id if available
                if hasattr(record.project_id, 'remote_id') and record.project_id.remote_id:
                    remote_sync_vals['project_id'] = record.project_id.remote_id
                    _logger.info(f"🔍 Mapping project_id: {record.project_id.id} ({record.project_id.name}) -> {record.project_id.remote_id}")
                else:
                    _logger.warning(f"⚠️ Project '{record.project_id.name}' has no remote_id, skipping project_id")
            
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
                _logger.info(f"✅ Successfully linked tasks bidirectionally")
                _logger.info(f"   Local task ID: {record.id} -> Remote task ID: {remote_id}")
                _logger.info(f"   Remote task now has remote_id: {record.id}")
                if 'project_id' in remote_sync_vals:
                    _logger.info(f"   Remote task project_id: {remote_sync_vals['project_id']}")
                return True
            else:
                _logger.warning(f"⚠️ Failed to update remote task with sync metadata")
                return False
                
        except Exception as e:
            _logger.error(f"❌ Error linking tasks bidirectionally: {str(e)}")
            _logger.error(f"❌ Local record: {record.id if record else 'None'}")
            _logger.error(f"❌ Remote ID: {remote_id}")
            return False

    @staticmethod
    def _update_local_task_with_remote_ids(env, record, remote_id, validated_vals):
        """
        Update local task with remote stage and project IDs after bidirectional linking.
        Uses the validated_vals we already have instead of making RPC calls.
        """
        try:
            if not record or not record.exists():
                _logger.warning(f"⚠️ Cannot update local task - record does not exist")
                return False
            
            if not remote_id:
                _logger.warning(f"⚠️ Cannot update local task - no remote_id provided")
                return False
            
            _logger.info(f"🔍 Updating local task {record.id} with remote IDs from validated_vals")
            
            # Extract remote stage and project IDs from the validated_vals we sent
            remote_stage_id = validated_vals.get('stage_id')
            remote_project_id = validated_vals.get('project_id')
            
            _logger.info(f"🔍 Remote task {remote_id} was created with stage_id: {remote_stage_id}, project_id: {remote_project_id}")
            
            # Prepare update values for local task
            local_update_vals = {}
            
            # Update stage_id if it exists on remote
            if remote_stage_id:
                # Find local stage by name (since stage names should match)
                # We need to get the stage name from the local record
                local_stage = None
                if hasattr(record, 'stage_id') and record.stage_id:
                    local_stage = record.stage_id
                    _logger.info(f"✅ Using existing local stage: {local_stage.name} (ID: {local_stage.id})")
                else:
                    # If no local stage, try to find one by name from the remote stage
                    # This is a fallback - we should have the stage already
                    _logger.warning(f"⚠️ No local stage found for task {record.id}")
                
                if local_stage:
                    # Verify the stage is correct for this project
                    if record.project_id in local_stage.project_ids:
                        _logger.info(f"✅ Stage '{local_stage.name}' is valid for project '{record.project_id.name}'")
                    else:
                        _logger.warning(f"⚠️ Stage '{local_stage.name}' is not valid for project '{record.project_id.name}'")
            
            # Update project_id if it exists on remote (should already match, but let's verify)
            if remote_project_id:
                # Find local project by remote_id
                local_project = env['project.project'].search([
                    ('remote_id', '=', remote_project_id)
                ], limit=1)
                
                if local_project:
                    if local_project.id != record.project_id.id:
                        local_update_vals['project_id'] = local_project.id
                        _logger.info(f"✅ Updated project mapping: remote project {remote_project_id} -> local project {local_project.id}")
                    else:
                        _logger.info(f"✅ Project mapping already correct: {record.project_id.name}")
                else:
                    _logger.warning(f"⚠️ Could not find local project with remote_id {remote_project_id}")
            
            # Update local task if we have any values to update
            if local_update_vals:
                record.with_context(skip_sync=True).write(local_update_vals)
                _logger.info(f"✅ Updated local task {record.id} with remote IDs: {local_update_vals}")
                return True
            else:
                _logger.info(f"⏭️ No remote IDs to update for local task {record.id} - already correct")
                return True
                
        except Exception as e:
            _logger.error(f"❌ Error updating local task with remote IDs: {str(e)}")
            _logger.error(f"❌ Local record: {record.id if record else 'None'}")
            _logger.error(f"❌ Remote ID: {remote_id}")
            return False

    @staticmethod
    def _ensure_user_exists(env, user_record):
        """Ensure user exists on remote server and return remote ID."""
        import logging
        _logger = logging.getLogger(__name__)
        
        try:
            _logger.info(f"🔍 Ensuring user '{user_record.name}' (login: {user_record.login}) exists on remote server")
            
            # Use the SyncHelper method for consistency
            from . import SyncHelper
            remote_user_id = SyncHelper._ensure_user_exists(env, user_record)
            
            if remote_user_id:
                _logger.info(f"✅ User '{user_record.name}' mapped to remote ID {remote_user_id}")
                return remote_user_id
            else:
                _logger.warning(f"⚠️ Failed to ensure user '{user_record.name}' exists on remote server")
                return None
                
        except Exception as e:
            _logger.error(f"❌ Error ensuring user '{user_record.name}' exists: {str(e)}")
            return None

    @staticmethod
    def _preprocess_sync_vals(env, record, sync_vals):
        """Preprocess sync values for remote compatibility."""
        # For now, just return the sync_vals as-is
        # This can be extended to handle specific field transformations
        return sync_vals
    
    @staticmethod
    def _ensure_stage_exists(env, stage_record, task_record=None):
        """Ensure stage exists on remote server and return its remote ID."""
        try:
            from .base import RPCClient
            
            # Get the project context to find the correct stage
            project_id = None
            
            # First try to get project from the task record (most accurate)
            if task_record and hasattr(task_record, 'project_id') and task_record.project_id:
                project = task_record.project_id
                if hasattr(project, 'remote_id') and project.remote_id:
                    project_id = project.remote_id
                    _logger.info(f"🔍 Looking for stage '{stage_record.name}' in task's project {project_id}")
                else:
                    _logger.warning(f"⚠️ Task project has no remote_id, using local ID {project.id}")
                    project_id = project.id
            elif hasattr(stage_record, 'project_ids') and stage_record.project_ids:
                # Fallback to stage's project_ids
                project = stage_record.project_ids[0]
                if hasattr(project, 'remote_id') and project.remote_id:
                    project_id = project.remote_id
                    _logger.info(f"🔍 Looking for stage '{stage_record.name}' in stage's project {project_id}")
                else:
                    _logger.warning(f"⚠️ Stage project has no remote_id, using local ID {project.id}")
                    project_id = project.id
            else:
                _logger.warning(f"⚠️ Stage '{stage_record.name}' has no project context, searching globally")
            
            # First, try to find existing stage by name AND project using cache
            try:
                stage_id = TaskSync._get_cached_stage_id(env, stage_record.name, project_id)
                if stage_id:
                    return stage_id
                else:
                    _logger.warning(f"⚠️ Stage '{stage_record.name}' not found on remote server")
                    return None
                
            except Exception as e:
                _logger.warning(f"⚠️ Could not search for remote stage '{stage_record.name}': {str(e)}")
            
            # If not found, try to create it
            try:
                stage_vals = {
                    'name': stage_record.name,
                    'sequence': stage_record.sequence,
                    'description': getattr(stage_record, 'description', '') or '',
                    'fold': stage_record.fold,
                    'color': stage_record.color,
                    'sync_source': 'remote'
                }
                
                # Add project_ids if we have a project context
                if project_id:
                    stage_vals['project_ids'] = [(6, 0, [project_id])]
                    _logger.info(f"🔍 Creating stage '{stage_record.name}' with project_ids {[project_id]}")
                
                # Create stage on remote server
                remote_stage_id = RPCClient.rpc_with_context(env, 'project.task.type', 'create', 
                    [stage_vals], {'skip_sync': True, 'from_sync': True}, timeout=10)
                
                if remote_stage_id:
                    _logger.info(f"✅ Created remote stage '{stage_record.name}' with ID {remote_stage_id}")
                    return remote_stage_id
                    
            except Exception as e:
                _logger.warning(f"⚠️ Could not create remote stage '{stage_record.name}': {str(e)}")
            
            return None
            
        except Exception as e:
            _logger.error(f"❌ Error ensuring stage exists for '{stage_record.name}': {str(e)}")
            return None
