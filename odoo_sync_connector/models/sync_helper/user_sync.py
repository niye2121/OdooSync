# -*- coding: utf-8 -*-
"""
User sync logic for Odoo sync connector.
Handles high-level sync operations for res.users model.
"""

import logging
from datetime import datetime
from .base import RPCClient
from .common import SyncCommon

_logger = logging.getLogger(__name__)


class UserSync:
    """High-level sync operations for res.users model."""
    
    @staticmethod
    def sync_create(env_or_record, record, vals):
        """
        Creates the given user record remotely through RPC.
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
            _logger.info(f"⏭️ Skipping sync for {record._name} '{record.login}' (from_sync context - preventing loops)")
            return None
        
        # 🚨 EMERGENCY FIX: Check if this is a sync operation by looking at the record
        if hasattr(record, 'sync_source') and record.sync_source == 'remote':
            _logger.info(f"⏭️ Skipping sync for {record._name} '{record.login}' (sync_source=remote - preventing loops)")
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
                _logger.warning(f"🚨 Emergency brake: {record._name} {record.login} has been synced {sync_count} times - stopping sync to prevent loop")
                return None
            setattr(env, sync_count_key, sync_count + 1)
        else:
            setattr(env, sync_count_key, 1)
        
        # Check remote server health before attempting sync
        _logger.info(f"🔍 Checking remote server health for {record._name} ID {record.id}")
        if not RPCClient.check_remote_server_health(env):
            _logger.warning(f"⚠️ Remote server unreachable or sync disabled, skipping {record._name} ID {record.id}")
            return None
        _logger.info(f"✅ Remote server health check passed for {record._name} ID {record.id}")
        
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
                sync_vals = UserSync._prepare_sync_vals_fast(env, record, vals)
            else:
                sync_vals = UserSync._prepare_sync_vals_fast(env, record)
            
            if not sync_vals:
                _logger.warning(f"⚠️ No sync values prepared for {record._name} ID {record.id}")
                return None
            
            # Preprocess sync values
            validated_vals = UserSync._preprocess_sync_vals(env, record, sync_vals)
            
            # Mark record as created from remote sync
            validated_vals['sync_source'] = 'remote'
            # Remove internal sync flags that don't exist on remote model
            validated_vals.pop('_sync_operation', None)
            
            # Create record remotely
            context = {'skip_sync': True, 'from_sync': True, 'from_user_creation': True}
            timeout = 30
            
            _logger.info(f"🚀 Creating {record._name} remotely with values: {list(validated_vals.keys())}")
            _logger.info(f"🔍 RPC context: {context}, timeout: {timeout}")
            
            remote_id = RPCClient.rpc_with_context(env, record._name, 'create', 
                [validated_vals], context, timeout=timeout)
            
            if remote_id:
                _logger.info(f"🚀 =============RPC Response received: {remote_id}")
                
                # Process remote ID
                if isinstance(remote_id, (list, tuple)):
                    remote_id = remote_id[0]
                
                _logger.info(f"🚀 =============Processed Remote ID: {remote_id}")
                
                # Set default groups for the user on remote server
                UserSync._set_default_groups(env, remote_id)
                
                # Update local record with remote_id
                _logger.info(f"🚀 =============Updating local record with remote_id: {remote_id}")
            else:
                _logger.error(f"❌ No remote_id received from RPC call for {record._name} ID {record.id}")
                return None
            
            # Read remote record's write_date
            try:
                remote_write_date = RPCClient.rpc(env, record._name, 'read', 
                    [remote_id], ['write_date'])
                if remote_write_date:
                    remote_write_date = remote_write_date[0]['write_date']
            except Exception:
                remote_write_date = None
            
            # Prepare mapped values for local record
            mapped_vals = {
                'remote_id': remote_id,
                'sync_source': 'local',  # Mark as synced from local
                'last_sync': SyncCommon.format_date(datetime.now())
            }
            
            _logger.info(f"🚀 =============Mapped Vals: {mapped_vals}")
            
            # Update remote record with sync metadata
            try:
                # Prepare sync metadata for remote record
                remote_sync_vals = {
                    'remote_id': record.id,  # Local record ID
                    'sync_source': 'remote',  # Mark as synced from remote
                    'last_sync': SyncCommon.format_date(datetime.now())
                }
                
                _logger.info(f"🔍 Attempting to update remote {record._name} ID {remote_id} with sync metadata: {remote_sync_vals}")
                
                # Update remote record with sync metadata
                RPCClient.rpc_with_context(env, record._name, 'write', 
                    [[remote_id], remote_sync_vals], context, timeout=10)
                
                _logger.info(f"✅ Updated {record._name} remotely with sync metadata (ID {remote_id})")
                
            except Exception as e:
                _logger.warning(f"⚠️ Could not update remote {record._name} with sync metadata: {str(e)}")
            
            # Update local record with remote_id and sync metadata
            record.with_context(skip_sync=True).write(mapped_vals)
            
            _logger.info(f"✅ Created {record._name} remotely with ID {remote_id}")
            return remote_id
            
        except Exception as e:
            _logger.error(f"❌ Sync create failed for {record._name}: {str(e)}")
            return None
        finally:
            # Always release the lock
            SyncCommon.release_sync_lock(env, lock_key)

    @staticmethod
    def sync_update(env, record, vals):
        """Update a user record remotely through RPC."""
        # Skip sync if this is a sync operation (prevent loops)
        if env.context.get('from_sync'):
            _logger.info(f"⏭️ Skipping sync update for {record._name} '{record.login}' (from_sync context - preventing loops)")
            return None
        
        # Check if this record is marked as coming from remote sync
        if hasattr(record, 'sync_source') and record.sync_source == 'remote':
            _logger.info(f"⏭️ Skipping sync update for {record._name} '{record.login}' (sync_source=remote - preventing loops)")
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
                _logger.warning(f"🚨 Emergency brake: {record._name} {record.login} has been synced {sync_count} times - stopping sync to prevent loop")
                return None
            setattr(env, sync_count_key, sync_count + 1)
        else:
            setattr(env, sync_count_key, 1)
        
        try:
            if not record.remote_id:
                _logger.warning(f"⚠️ No remote_id for {record._name} ID {record.id} - skipping update")
                return None
            
            # Map local IDs to remote IDs
            mapped_vals = UserSync._map_local_to_remote_ids(env, record, vals)
            if not mapped_vals:
                _logger.info(f"⏭️ No mappable fields for {record._name} ID {record.id}")
                return None
            
            # Preprocess sync values
            validated_vals = UserSync._preprocess_sync_vals(env, record, mapped_vals)
            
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
            return None

    @staticmethod
    def sync_delete(env, record):
        """Delete a user record remotely through RPC."""
        try:
            if not record.remote_id:
                _logger.warning(f"⚠️ No remote_id for {record._name} ID {record.id} - skipping delete")
                return None
            
            # Delete remotely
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
    def _set_default_groups(env, remote_user_id):
        """Set default groups for a user on the remote server."""
        try:
            # Find default groups on remote server
            # Internal User group (base.group_user)
            internal_group_domain = [('name', '=', 'Internal User')]
            internal_groups = RPCClient.rpc(env, 'res.groups', 'search_read', 
                [internal_group_domain, ['id']], 1)
            
            # Project User group (project.group_project_user) 
            project_group_domain = [('name', '=', 'Project / User')]
            project_groups = RPCClient.rpc(env, 'res.groups', 'search_read', 
                [project_group_domain, ['id']], 1)
            
            # Collect group IDs
            group_ids = []
            if internal_groups:
                group_ids.append(internal_groups[0]['id'])
                _logger.info(f"✅ Found Internal User group with ID {internal_groups[0]['id']}")
            if project_groups:
                group_ids.append(project_groups[0]['id'])
                _logger.info(f"✅ Found Project User group with ID {project_groups[0]['id']}")
            
            # Set groups for the user
            if group_ids:
                context = {'skip_sync': True, 'from_sync': True}
                RPCClient.rpc_with_context(env, 'res.users', 'write', 
                    [[remote_user_id], {'groups_id': [(6, 0, group_ids)]}], context, timeout=10)
                _logger.info(f"✅ Set default groups for remote user {remote_user_id}: {group_ids}")
            else:
                _logger.warning(f"⚠️ Could not find default groups on remote server for user {remote_user_id}")
                
        except Exception as e:
            _logger.warning(f"⚠️ Could not set default groups for remote user {remote_user_id}: {e}")

    @staticmethod
    def _prepare_sync_vals_fast(env, record, vals_list=None):
        """Prepare sync values efficiently for users."""
        try:
            sync_vals = {}
            
            # Get remote fields for validation
            remote_fields = SyncCommon.get_remote_fields(env, record._name)
            
            # Determine which fields to process
            if vals_list:
                fields_to_process = set(vals_list.keys())
            else:
                fields_to_process = set(record._fields.keys())
            
            # Ensure name field is set (required for contacts)
            if not record.name and record.login:
                record.name = record.login
                _logger.info(f"🔧 Set name field to login '{record.login}' for user sync")
            
            # Always include name field (required for contacts)
            sync_vals['name'] = record.name or record.login or 'User'
            _logger.info(f"🔧 Ensured name field is set: '{sync_vals['name']}'")
            
            # Explicitly exclude groups_id and other problematic fields
            if 'groups_id' in sync_vals:
                del sync_vals['groups_id']
                _logger.info("🔧 Removed groups_id from sync values (not needed for sync)")
            if 'implied_ids' in sync_vals:
                del sync_vals['implied_ids']
                _logger.info("🔧 Removed implied_ids from sync values (not needed for sync)")
            if 'trans_implied_ids' in sync_vals:
                del sync_vals['trans_implied_ids']
                _logger.info("🔧 Removed trans_implied_ids from sync values (not needed for sync)")
            
            # Set default groups for users created from task assignees
            # This prevents the foreign key constraint error with groups_id
            if not sync_vals.get('groups_id'):
                # Set default groups: Internal User (base.group_user) and Project User (project.group_project_user)
                # We'll use the remote group IDs, but for now we'll let the remote server handle this
                _logger.info("🔧 Setting default groups for user (Internal User + Project User)")
                # Don't set groups_id here - let the remote server handle it with defaults
            
            for field_name in fields_to_process:
                if field_name in ['id', 'create_date', 'write_date', 'create_uid', 'write_uid', 
                                'remote_id', 'last_sync', 'sync_source', 'is_enterprise', 'is_synced_to_remote', 'sync_config_id',
                                'groups_id', 'implied_ids', 'trans_implied_ids']:
                    _logger.debug(f"ℹ️ Skipping field {field_name} (not needed for sync)")
                    continue
                
                try:
                    field = record._fields.get(field_name)
                    if field and (field.compute or field.related):
                        continue
                    
                    value = getattr(record, field_name)
                    if value is not None:
                        # Handle binary fields (images, attachments, etc.)
                        if isinstance(value, bytes):
                            _logger.info(f"🔧 Skipping binary field {field_name} (bytes data not JSON serializable)")
                            continue
                        
                        # Skip Many2many fields that can't be JSON serialized
                        if field and field.type == 'many2many':
                            # Skip groups_id and other complex Many2many fields
                            if field_name in ['groups_id', 'implied_ids', 'trans_implied_ids']:
                                _logger.debug(f"ℹ️ Skipping Many2many field {field_name} (not JSON serializable)")
                                continue
                            # For other Many2many fields, try to convert to IDs
                            elif hasattr(value, 'ids'):
                                sync_vals[field_name] = [(6, 0, value.ids)]
                            else:
                                sync_vals[field_name] = value
                        else:
                            sync_vals[field_name] = value
                except Exception as e:
                    _logger.warning(f"⚠️ Skipped field {field_name}: {str(e)}")
                    continue
            
            return sync_vals
        except Exception as e:
            _logger.error(f"❌ Failed to prepare sync vals: {str(e)}")
            return {}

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
    def _map_local_to_remote_ids(env, record, vals):
        """Map local IDs to remote IDs for sync operations."""
        try:
            mapped_vals = vals.copy()
            
            # Handle partner_id mapping (user's related partner)
            if 'partner_id' in mapped_vals and mapped_vals['partner_id']:
                partner = env['res.partner'].browse(mapped_vals['partner_id'])
                if partner.remote_id:
                    mapped_vals['partner_id'] = partner.remote_id
                else:
                    # Use the improved _ensure_partner_exists method
                    from . import SyncHelper
                    remote_partner_id = SyncHelper._ensure_partner_exists(env, partner)
                    if remote_partner_id:
                        mapped_vals['partner_id'] = remote_partner_id
                    else:
                        del mapped_vals['partner_id']
            
            return mapped_vals
        except Exception as e:
            _logger.error(f"❌ Failed to map local to remote IDs: {str(e)}")
            return vals
    
    @staticmethod
    def _ensure_user_exists(env, user_record):
        """Ensure user exists on remote server and return remote ID."""
        if not user_record or not user_record.exists():
            return False
        
        # If user already has remote_id, return it
        if hasattr(user_record, 'remote_id') and user_record.remote_id:
            return user_record.remote_id
        
        # Check if user already exists on remote by login
        try:
            existing_users = RPCClient.rpc(env, 'res.users', 'search_read', 
                [('login', '=', user_record.login)], ['id'])
            if existing_users:
                remote_id = existing_users[0]['id']
                # Update local user with remote_id
                user_record.with_context(skip_sync=True).write({
                    'remote_id': remote_id,
                    'sync_source': 'remote',
                    'last_sync': SyncCommon.format_date(datetime.now())
                })
                _logger.info(f"✅ Found existing user '{user_record.login}' on remote (ID: {remote_id})")
                return remote_id
        except Exception as e:
            _logger.warning(f"⚠️ Could not check for existing user '{user_record.login}': {str(e)}")
        
        # If not found, create it on remote
        try:
            # Prepare user sync values
            user_vals = {
                'login': user_record.login,
                'name': user_record.name or user_record.login,  # Ensure name is set
                'active': user_record.active,
                'sync_source': 'remote'
            }
            
            # Create user remotely
            context = {'skip_sync': True, 'from_sync': True}
            remote_id = RPCClient.rpc_with_context(env, 'res.users', 'create', 
                [user_vals], context, timeout=10)
            
            if remote_id:
                # Update local user with remote_id
                user_record.with_context(skip_sync=True).write({
                    'remote_id': remote_id,
                    'sync_source': 'local',
                    'last_sync': SyncCommon.format_date(datetime.now())
                })
                _logger.info(f"✅ Created user '{user_record.login}' on remote (ID: {remote_id})")
                return remote_id
            else:
                _logger.warning(f"⚠️ Failed to create user '{user_record.login}' on remote")
                return user_record.id
                
        except Exception as e:
            _logger.error(f"❌ Error syncing user '{user_record.login}': {str(e)}")
            return user_record.id
