# -*- coding: utf-8 -*-
"""
Project stage (task type) sync logic for Odoo sync connector.
Handles high-level sync operations for project.task.type model.
"""

import logging
from datetime import datetime
from .base import RPCClient
from .common import SyncCommon

_logger = logging.getLogger(__name__)


class StageSync:
    """High-level sync operations for project.task.type model."""
    
    @staticmethod
    def sync_create(env_or_record, record, vals):
        """
        Creates the given stage record remotely through RPC.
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
        
        # 🚨 EMERGENCY FIX: Check if this is a sync operation by looking at the record
        # This works even if the Community server has old code
        if hasattr(record, 'sync_source') and record.sync_source == 'remote':
            _logger.info(f"⏭️ Skipping sync for {record._name} '{record.name}' (sync_source=remote - preventing loops)")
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
        
        # 🚨 EMERGENCY BRAKE: Prevent sync loops
        sync_count_key = f"_sync_count_{record._name}_{record.id}"
        if hasattr(env, sync_count_key):
            sync_count = getattr(env, sync_count_key)
            if sync_count >= 3:
                _logger.warning(f"🚨 Emergency brake: {record._name} {record.name} has been synced {sync_count} times - stopping sync to prevent loop")
                return None
            setattr(env, sync_count_key, sync_count + 1)
        else:
            setattr(env, sync_count_key, 1)
        
        # Acquire sync lock to prevent concurrent operations
        lock_key = SyncCommon.get_sync_lock_key(record)
        if not SyncCommon.acquire_sync_lock(env, lock_key):
            _logger.info(f"⏭️ Sync already in progress for {record._name} ID {record.id} - skipping")
            return None
        
        try:
            # Get sync configuration
            config = RPCClient.get_config(env)
            if not config:
                _logger.warning(f"⚠️ No active sync configuration found, skipping sync for {record._name} ID {record.id}")
                return None
            
            # Prepare sync values
            if vals:
                sync_vals = StageSync._prepare_sync_vals_fast(env, record, vals)
            else:
                sync_vals = StageSync._prepare_sync_vals_fast(env, record)
            
            if not sync_vals:
                _logger.warning(f"⚠️ No sync values prepared for {record._name} ID {record.id}")
                return None
            
            # Preprocess sync values
            validated_vals = StageSync._preprocess_sync_vals(env, record, sync_vals)
            
            # Mark record as created from remote sync
            validated_vals['sync_source'] = 'remote'
            
            # Auto-inject project_ids for project.task.type if missing
            proj_val = validated_vals.get('project_ids')
            if not proj_val or (isinstance(proj_val, list) and proj_val == [(6, 0, [])]):
                _logger.warning(f"⚙️ Injecting missing project_ids inside sync_create() for {record._name} ID {record.id}")
                # Try to get project from context or record
                active_project_id = env.context.get('active_project_id')
                if active_project_id:
                    project = env['project.project'].browse(active_project_id)
                    if project.exists() and project.remote_id:
                        validated_vals['project_ids'] = [(6, 0, [project.remote_id])]
                        _logger.info(f"✅ Injected project_ids [{project.remote_id}] from context")
            
            # Create record remotely
            context = {'skip_sync': True, 'from_sync': True}
            timeout = 10  # Shorter timeout for stages
            
            remote_id = RPCClient.rpc_with_context(env, record._name, 'create', 
                [validated_vals], context, timeout=timeout)
            
            if remote_id:
                _logger.info(f"🚀 =============RPC Response received: {remote_id}")
                
                # Process remote ID
                if isinstance(remote_id, (list, tuple)):
                    remote_id = remote_id[0]
                
                _logger.info(f"🚀 =============Processed Remote ID: {remote_id}")
                
                # Update local record with remote_id FIRST
                mapped_vals = {
                    'remote_id': remote_id,
                    'sync_source': 'local',  # Mark as synced from local
                    'last_sync': SyncCommon.format_date(datetime.now())
                }
                
                record.with_context(skip_sync=True).write(mapped_vals)
                
                # 🚨 CRITICAL: Only attempt bidirectional linking if we're not in a sync context
                # This prevents the infinite loop
                if not env.context.get('from_sync') and not env.context.get('skip_sync'):
                    try:
                        # Prepare sync metadata for remote record
                        remote_sync_vals = {
                            'remote_id': record.id,  # Local record ID becomes remote_id on remote
                            'sync_source': 'remote',  # Mark as synced from remote
                            'last_sync': SyncCommon.format_date(datetime.now())
                        }
                        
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
                        
                        _logger.info(f"🔍 RPC write result: {result}")
                        _logger.info(f"✅ Updated {record._name} remotely with sync metadata (ID {remote_id})")
                    except Exception as e:
                        _logger.error(f"❌ Could not update remote {record._name} with sync metadata: {str(e)}")
                        _logger.error(f"❌ Remote sync vals attempted: {remote_sync_vals}")
                        _logger.error(f"❌ Context used: {strict_context}")
                else:
                    _logger.info(f"⏭️ Skipping bidirectional linking due to sync context (from_sync={env.context.get('from_sync')}, skip_sync={env.context.get('skip_sync')})")
                
                # Handle project_ids linking after creation
                StageSync._handle_project_ids_after_creation(env, record, validated_vals, remote_id)
                
                _logger.info(f"✅ Created {record._name} remotely with ID {remote_id}")
                return remote_id
            
            return None
            
        except Exception as e:
            _logger.error(f"❌ Sync create failed for {record._name}: {str(e)}")
            # If it's a timeout, disable sync temporarily
            if 'timeout' in str(e).lower() or 'read timed out' in str(e).lower():
                _logger.warning(f"🚨 RPC timeout detected, disabling sync for 5 minutes")
                import time
                env._sync_disabled = True
                env._sync_disabled_until = time.time() + 300  # 5 minutes
            return None
        finally:
            SyncCommon.release_sync_lock(env, lock_key)

    @staticmethod
    def _handle_project_ids_after_creation(env, record, validated_vals, remote_id):
        """Handle project_ids linking after stage creation."""
        try:
            project_ids = validated_vals.get('project_ids')
            if not project_ids:
                return
            
            # Extract actual project IDs
            actual_ids = []
            if isinstance(project_ids, list):
                for item in project_ids:
                    if isinstance(item, (list, tuple)) and len(item) == 3 and item[0] == 6:
                        actual_ids.extend(item[2])
            
            if actual_ids:
                # Validate that all project IDs exist on remote side before linking
                valid_remote_ids = []
                for project_id in actual_ids:
                    try:
                        # Check if project exists on remote side
                        remote_project = RPCClient.rpc(env, 'project.project', 'read', [project_id], ['id'])
                        if remote_project:
                            valid_remote_ids.append(project_id)
                            _logger.info(f"✅ Project {project_id} exists on remote side")
                        else:
                            _logger.warning(f"⚠️ Project {project_id} does not exist on remote side - skipping")
                    except Exception as e:
                        _logger.warning(f"⚠️ Could not validate project {project_id} on remote side: {str(e)}")
                
                if valid_remote_ids:
                    try:
                        # Only link to projects that exist on remote side
                        valid_project_ids = [(6, 0, valid_remote_ids)]
                        RPCClient.rpc_with_context(env, record._name, 'write', 
                            [[remote_id], {'project_ids': valid_project_ids}], 
                            {'skip_sync': True, 'from_sync': True})
                        _logger.info(f"✅ Updated {record._name} with valid project_ids: {valid_remote_ids}")
                    except Exception as e:
                        if 'ValidationError' in str(type(e).__name__) or 'constraint' in str(e).lower():
                            _logger.warning(f"⚠️ Could not update project_ids for {record._name} due to constraint error - skipping: {str(e)}")
                        else:
                            _logger.warning(f"⚠️ Could not update project_ids for {record._name}: {str(e)}")
                else:
                    _logger.warning(f"⚠️ No valid remote projects found for {record._name} - skipping project linking")
        except Exception as e:
            _logger.error(f"❌ Error handling project_ids after creation: {str(e)}")

    @staticmethod
    def sync_update(env, record, vals):
        """Update a stage record remotely."""
        # 🚨 CRITICAL: Prevent bidirectional sync loops - CHECK FIRST!
        if env.context.get('from_sync'):
            _logger.info(f"⏭️ Skipping sync update for {record._name} '{record.name}' (from_sync context - preventing loops)")
            return None
        
        # 🚨 EMERGENCY FIX: Check if this is a sync operation by looking at the record
        # This works even if the Community server has old code
        if hasattr(record, 'sync_source') and record.sync_source == 'remote':
            _logger.info(f"⏭️ Skipping sync update for {record._name} '{record.name}' (sync_source=remote - preventing loops)")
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
        
        # 🚨 EMERGENCY BRAKE: Prevent sync loops
        sync_count_key = f"_sync_count_{record._name}_{record.id}"
        if hasattr(env, sync_count_key):
            sync_count = getattr(env, sync_count_key)
            if sync_count >= 3:
                _logger.warning(f"🚨 Emergency brake: {record._name} {record.name} has been synced {sync_count} times - stopping sync to prevent loop")
                return None
            setattr(env, sync_count_key, sync_count + 1)
        else:
            setattr(env, sync_count_key, 1)
        
        if not record.remote_id:
            _logger.warning(f"⚠️ No remote_id for {record._name} ID {record.id} - skipping update")
            return None
        
        try:
            # Prepare sync values
            sync_vals = StageSync._prepare_sync_vals_fast(env, record, vals)
            if not sync_vals:
                return None
            
            # Preprocess sync values
            validated_vals = StageSync._preprocess_sync_vals(env, record, sync_vals)
            
            # Update remotely
            context = {'skip_sync': True, 'from_sync': True}
            result = RPCClient.rpc_with_context(env, record._name, 'write', 
                [[record.remote_id], validated_vals], context, timeout=10)
            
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
                env._sync_disabled_until = time.time() + 300  # 5 minutes
            return None

    @staticmethod
    def sync_delete(env, record):
        """Delete a stage record remotely."""
        if not record.remote_id:
            _logger.info(f"⏭️ No remote_id for {record._name} ID {record.id} - skipping delete")
            return None
        
        try:
            context = {'skip_sync': True, 'from_sync': True}
            result = RPCClient.rpc_with_context(env, record._name, 'unlink', 
                [[record.remote_id]], context, timeout=10)
            
            if result:
                _logger.info(f"✅ Deleted {record._name} remotely (ID {record.remote_id})")
                return result
            
            return None
        except Exception as e:
            _logger.error(f"❌ Sync delete failed for {record._name}: {str(e)}")
            return None

    @staticmethod
    def _prepare_sync_vals_fast(env, record, vals_list=None):
        """Prepare sync values efficiently for stages."""
        sync_vals = {}
        skip_fields = {
            'id', 'remote_id', 'last_sync', 'sync_source', 'is_synced_to_remote',
            'create_uid', 'create_date', 'write_uid', 'write_date'
        }
        
        # Determine fields to process
        field_names = set(vals_list.keys()) if vals_list else set(record._fields.keys())
        
        for fname in field_names:
            if fname in skip_fields:
                continue
                
            field = record._fields.get(fname)
            if not field or field.compute or field.related:
                continue
            
            try:
                val = getattr(record, fname)
                
                # Skip None or empty values (but keep False for booleans)
                if val is None or (isinstance(val, str) and not val.strip()):
                    continue
                
                if field.type == 'many2one':
                    if val and hasattr(val, 'remote_id') and val.remote_id:
                        sync_vals[fname] = val.remote_id
                    else:
                        sync_vals[fname] = val.id if val else False
                        
                elif field.type == 'many2many':
                    if val:
                        remote_ids = []
                        for item in val:
                            if hasattr(item, 'remote_id') and item.remote_id:
                                remote_ids.append(item.remote_id)
                            else:
                                remote_ids.append(item.id)
                        sync_vals[fname] = [(6, 0, remote_ids)]
                    else:
                        sync_vals[fname] = False
                        
                else:
                    sync_vals[fname] = val
                    
            except Exception as e:
                _logger.debug(f"⚠️ Skipped field {fname} due to error: {e}")
                continue
        
        return sync_vals

    @staticmethod
    def _preprocess_sync_vals(env, record, sync_vals):
        """Preprocess sync values for remote compatibility."""
        processed_vals = sync_vals.copy()
        
        # Handle project_ids specifically for stages
        if 'project_ids' in processed_vals:
            project_ids = processed_vals['project_ids']
            if isinstance(project_ids, list) and project_ids:
                # Ensure it's in the correct ORM format
                if isinstance(project_ids[0], (list, tuple)) and len(project_ids[0]) == 3:
                    # Already in ORM format: [(6, 0, [ids])]
                    pass
                else:
                    # Convert to ORM format
                    processed_vals['project_ids'] = [(6, 0, project_ids)]
            else:
                # Empty or invalid project_ids
                processed_vals['project_ids'] = [(6, 0, [])]
        
        return processed_vals
