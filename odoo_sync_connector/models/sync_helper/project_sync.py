# -*- coding: utf-8 -*-
"""
Project-specific sync logic for Odoo sync connector.
Handles high-level sync operations for project.project model.
"""

import logging
from datetime import datetime
from .base import RPCClient
from .common import SyncCommon
from .alias_utils import AliasUtils

_logger = logging.getLogger(__name__)


class ProjectSync:
    """High-level sync operations for project.project model."""
    
    @staticmethod
    def sync_create(env_or_record, record, vals):
        """
        Creates the given project record remotely through RPC.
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
                sync_vals = ProjectSync._prepare_sync_vals_fast(env, record, vals)
            else:
                sync_vals = ProjectSync._prepare_sync_vals_fast(env, record)
            
            if not sync_vals:
                _logger.warning(f"⚠️ No sync values prepared for {record._name} ID {record.id}")
                return None
            
            # Preprocess sync values
            validated_vals = ProjectSync._preprocess_sync_vals(env, record, sync_vals)
            
            # Mark record as created from remote sync
            validated_vals['sync_source'] = 'remote'
            
            # Auto-inject project_id for project.task if missing
            if record._name == 'project.task':
                project_id_val = validated_vals.get('project_id')
                if not project_id_val:
                    _logger.warning(f"⚙️ Injecting missing project_id inside sync_create() for {record._name} ID {record.id}")
                    if hasattr(record, 'project_id') and record.project_id:
                        project = record.project_id
                        if project.exists():
                            remote_id = project.remote_id or project.id
            
            # Auto-inject project_ids for project.task.type if missing
            if record._name == 'project.task.type':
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
            timeout = 10 if record._name == 'project.task.type' else 30
            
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
                    'remote_id': record.id,  # Local record ID becomes remote_id on remote
                    'sync_source': 'remote',  # Mark as synced from remote
                    'last_sync': SyncCommon.format_date(datetime.now())
                }
                
                _logger.info(f"🔍 Attempting to update remote {record._name} ID {remote_id} with sync metadata: {remote_sync_vals}")
                
                result = RPCClient.rpc_with_context(env, record._name, 'write', 
                    [[remote_id], remote_sync_vals], context)
                
                _logger.info(f"🔍 RPC write result: {result}")
                _logger.info(f"✅ Updated {record._name} remotely with sync metadata (ID {remote_id})")
            except Exception as e:
                _logger.error(f"❌ Could not update remote {record._name} with sync metadata: {str(e)}")
                _logger.error(f"❌ Remote sync vals attempted: {remote_sync_vals}")
                _logger.error(f"❌ Context used: {context}")
            
            # Update local record
            record.with_context(skip_sync=True).write(mapped_vals)
            
            # Handle alias for projects
            if record._name == 'project.project':
                # Note: Alias is automatically created by Odoo when project is created remotely
                # Now we need to link the aliases bidirectionally
                try:
                    AliasUtils.link_aliases_bidirectionally(env, record, remote_id)
                except Exception as e:
                    _logger.warning(f"⚠️ Could not link aliases for project {record.name}: {str(e)}")
                    # Continue anyway - the project is already created
            
            _logger.info(f"✅ Created {record._name} remotely with ID {remote_id}")
            return remote_id
            
        except Exception as e:
            _logger.error(f"❌ Sync create failed for {record._name}: {str(e)}")
            return None
        finally:
            SyncCommon.release_sync_lock(env, lock_key)

    @staticmethod
    def sync_update(env, record, vals):
        """Update a stage record remotely."""
        # 🚨 CRITICAL: Prevent bidirectional sync loops - CHECK FIRST!
        if env.context.get('from_sync'):
            _logger.info(f"⏭️ Skipping sync update for {record._name} '{record.name}' (from_sync context - preventing loops)")
            return None
        
        # 🚨 EMERGENCY FIX: Check if this is a sync operation by looking at the record
        # This works even if the Community server has old code
        # BUT: Allow sync if this is a local update (not from sync context)
        if (hasattr(record, 'sync_source') and record.sync_source == 'remote' and 
            not env.context.get('from_sync') and not env.context.get('skip_sync')):
            # This is a local update to a previously synced project - allow it to sync
            _logger.info(f"🔄 Allowing sync for {record._name} '{record.name}' (local update to remote-sourced project)")
        elif hasattr(record, 'sync_source') and record.sync_source == 'remote':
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
        
        try:
            # Avoid churning on tag linking updates that are internal only
            if record._name == 'project.tags':
                skip_keys = {'remote_id', 'sync_source', 'last_sync', 'write_date', 'write_uid'}
                if not vals or set(vals.keys()).issubset(skip_keys):
                    return False
            
            if not record.remote_id:
                _logger.warning(f"⚠️ No remote_id for {record._name} ID {record.id} - skipping update")
                return None
            
            # Map local IDs to remote IDs
            mapped_vals = ProjectSync._map_local_to_remote_ids(env, record, vals)
            if not mapped_vals:
                _logger.info(f"⏭️ No mappable fields for {record._name} ID {record.id}")
                return None
            
            # Preprocess sync values
            validated_vals = ProjectSync._preprocess_sync_vals(env, record, mapped_vals)
            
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
                env._sync_disabled_until = time.time() + 300 # 5 minutes
            return None

    @staticmethod
    def sync_delete(env, record):
        """Delete a record remotely."""
        try:
            if not record.remote_id:
                _logger.warning(f"⚠️ No remote_id for {record._name} ID {record.id} - skipping delete")
                return False
            
            # Delete remotely
            context = {'skip_sync': True, 'from_sync': True}
            result = RPCClient.rpc_with_context(env, record._name, 'unlink', 
                [[record.remote_id]], context)
            
            if result:
                _logger.info(f"✅ Deleted {record._name} remotely (ID {record.remote_id})")
                return True
            return False
            
        except Exception as e:
            _logger.error(f"❌ Sync delete failed for {record._name}: {str(e)}")
            return False

    @staticmethod
    def _prepare_sync_vals_fast(env, record, vals_list=None):
        """Prepare sync values efficiently."""
        try:
            sync_vals = {}
            
            # Get remote fields for validation
            remote_fields = SyncCommon.get_remote_fields(env, record._name)
            
            # Determine which fields to process
            if vals_list:
                fields_to_process = set(vals_list.keys())
            else:
                fields_to_process = set(record._fields.keys())
            
            # Always include alias fields if they have values (for project sync)
            # Check both the record and the original vals_list for alias values
            alias_name_value = None
            alias_domain_id_value = None
            
            # First try to get from vals_list (original values)
            if vals_list:
                alias_name_value = vals_list.get('alias_name')
                alias_domain_id_value = vals_list.get('alias_domain_id')
            
            # If not in vals_list, try to get from the record (computed values)
            if not alias_name_value and hasattr(record, 'alias_name') and record.alias_name:
                alias_name_value = record.alias_name
            if not alias_domain_id_value and hasattr(record, 'alias_domain_id') and record.alias_domain_id:
                alias_domain_id_value = record.alias_domain_id
            
            # Add to fields_to_process if we have values
            if alias_name_value:
                fields_to_process.add('alias_name')
            # Skip alias_domain_id - let Odoo handle it automatically
            
            # Always include tag_ids if the record has tags
            if hasattr(record, 'tag_ids') and record.tag_ids:
                fields_to_process.add('tag_ids')
            
            for field_name in fields_to_process:
                if field_name in ['id', 'create_date', 'write_date', 'create_uid', 'write_uid', 
                                'remote_id', 'last_sync', 'sync_source', 'is_enterprise', 'is_synced_to_remote', 'sync_config_id']:
                    continue
                
                try:
                    field = record._fields.get(field_name)
                    if field and (field.compute or field.related) and field_name not in ['alias_name', 'alias_domain_id']:
                        continue
                    
                    # Special handling for alias-related fields
                    if field_name in ['alias_name', 'alias_domain_id']:
                        # Only sync alias_name, let Odoo handle alias_domain_id automatically
                        if field_name == 'alias_name' and alias_name_value:
                            sync_vals[field_name] = alias_name_value
                        elif field_name == 'alias_domain_id':
                            # Skip alias_domain_id - let Odoo handle it automatically
                            continue
                        else:
                            # Fallback to getting from alias_id record if it exists
                            if hasattr(record, 'alias_id') and record.alias_id:
                                if field_name == 'alias_name':
                                    sync_vals[field_name] = record.alias_id.alias_name or False
                                elif field_name == 'alias_domain_id':
                                    # Skip alias_domain_id - let Odoo handle it automatically
                                    continue
                            else:
                                # Get from vals_list
                                val = vals_list.get(field_name) if vals_list else False
                                if field_name == 'alias_name':
                                    sync_vals[field_name] = val
                                elif field_name == 'alias_domain_id':
                                    # Skip alias_domain_id - let Odoo handle it automatically
                                    continue
                        continue
                    
                    # Special handling for tag_ids field
                    if field_name == 'tag_ids':
                        if hasattr(record, 'tag_ids') and record.tag_ids:
                            remote_tag_ids = []
                            failed_tags = []
                            
                            for tag in record.tag_ids:
                                try:
                                    remote_tag_id = record._ensure_tag_exists(tag)
                                    if remote_tag_id:
                                        remote_tag_ids.append(remote_tag_id)
                                    else:
                                        failed_tags.append(tag.name)
                                        _logger.warning(f"⚠️ Could not sync tag '{tag.name}' - skipping from project sync")
                                except Exception as e:
                                    failed_tags.append(tag.name)
                                    _logger.error(f"❌ Error syncing tag '{tag.name}': {str(e)}")
                            
                            if remote_tag_ids:
                                sync_vals[field_name] = [(6, 0, remote_tag_ids)]
                                if failed_tags:
                                    _logger.warning(f"⚠️ Project sync will include {len(remote_tag_ids)} tags, skipped {len(failed_tags)} failed tags")
                            else:
                                sync_vals[field_name] = False
                                if failed_tags:
                                    _logger.warning(f"⚠️ No tags could be synced for project - all {len(failed_tags)} tags failed")
                        else:
                            sync_vals[field_name] = False
                        continue
                    
                    value = getattr(record, field_name)
                    if value is not None:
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
            
            # Handle project_id mapping
            if 'project_id' in mapped_vals and mapped_vals['project_id']:
                project = env['project.project'].browse(mapped_vals['project_id'])
                if project.remote_id:
                    mapped_vals['project_id'] = project.remote_id
                else:
                    del mapped_vals['project_id']
            
            # Handle user_id mapping
            if 'user_id' in mapped_vals and mapped_vals['user_id']:
                user = env['res.users'].browse(mapped_vals['user_id'])
                if user.remote_id:
                    mapped_vals['user_id'] = user.remote_id
                else:
                    del mapped_vals['user_id']
            
            # Handle partner_id mapping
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

            # Handle tag_ids (many2many) mapping explicitly to remote IDs
            if 'tag_ids' in mapped_vals and mapped_vals['tag_ids']:
                commands = mapped_vals['tag_ids']
                remote_ids = set()
                add_commands = []
                has_replace = any(isinstance(c, (list, tuple)) and c and c[0] == 6 for c in commands)
                
                # Always start from existing remote tags to avoid accidental removal
                try:
                    if hasattr(record, 'tag_ids') and record.tag_ids:
                        for t in record.tag_ids:
                            rid0 = record._ensure_tag_exists(t)
                            if rid0:
                                remote_ids.add(rid0)
                except Exception:
                    pass

                def to_remote_id(tag_id_or_record):
                    # record provided
                    if hasattr(tag_id_or_record, 'id'):
                        return record._ensure_tag_exists(tag_id_or_record)
                    # integer id → browse record
                    tag_rec = env['project.tags'].browse(tag_id_or_record)
                    if tag_rec.exists():
                        return record._ensure_tag_exists(tag_rec)
                    return None

                for cmd in commands:
                    if not isinstance(cmd, (list, tuple)):
                        continue
                    if not cmd:
                        continue
                    op = cmd[0]
                    if op == 0 and len(cmd) > 2:  # (0, 0, vals)
                        vals0 = cmd[2] or {}
                        name = vals0.get('name')
                        if name:
                            # try to find/create on remote via ensure
                            tmp = env['project.tags'].create({'name': name})
                            rid = to_remote_id(tmp)
                            if rid:
                                remote_ids.add(rid)
                                if not has_replace:
                                    add_commands.append((4, rid))
                    elif op == 4 and len(cmd) > 1:  # (4, id)
                        rid = to_remote_id(cmd[1])
                        if rid:
                            remote_ids.add(rid)
                            if not has_replace:
                                add_commands.append((4, rid))
                    elif op == 6 and len(cmd) > 2:  # (6, 0, ids)
                        # Interpret as desired set, but merge with current to preserve unless explicit replace requested via context
                        desired = set()
                        for tid in (cmd[2] or []):
                            rid = to_remote_id(tid)
                            if rid:
                                desired.add(rid)
                        if env.context.get('replace_tags'):  # explicit replace
                            remote_ids = desired
                        else:
                            remote_ids |= desired
                    # Ignore unlink operations on remote to avoid FK issues

                if has_replace or not add_commands:
                    # Send a single replace with the merged set to avoid removals
                    mapped_vals['tag_ids'] = [(6, 0, list(remote_ids))]
                else:
                    # Append semantics: send (4, rid) per new tag
                    mapped_vals['tag_ids'] = add_commands or False
            
            return mapped_vals
        except Exception as e:
            _logger.error(f"❌ Failed to map local to remote IDs: {str(e)}")
            return vals
