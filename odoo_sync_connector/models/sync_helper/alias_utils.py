# -*- coding: utf-8 -*-
"""
Mail alias utilities for Odoo sync connector.
Handles alias linking, reading, writing, and validation.
"""

import logging
from datetime import datetime
from .base import RPCClient
from .common import SyncCommon

_logger = logging.getLogger(__name__)


class AliasUtils:
    """Utilities for managing mail aliases during sync operations."""
    
    @staticmethod
    def find_remote_alias(env, project_remote_id):
        """Find the alias for a remote project."""
        try:
            # Search for alias by alias_parent_thread_id
            aliases = RPCClient.rpc(env, 'mail.alias', 'search_read', 
                [[('alias_parent_thread_id', '=', project_remote_id)], 
                 ['id', 'alias_name', 'alias_parent_thread_id']])
            
            if aliases:
                alias = aliases[0]
                _logger.info(f"✅ Found remote alias for project {project_remote_id}: {alias}")
                return alias
            
            # Fallback: search by alias_defaults
            aliases = RPCClient.rpc(env, 'mail.alias', 'search_read', 
                [[('alias_defaults', 'ilike', f'"res_model":"project.project","res_id":{project_remote_id}')], 
                 ['id', 'alias_name', 'alias_parent_thread_id']])
            
            if aliases:
                alias = aliases[0]
                _logger.info(f"✅ Found remote alias by alias_defaults for project {project_remote_id}: {alias}")
                return alias
            
            _logger.warning(f"⚠️ No alias found for remote project {project_remote_id}")
            return None
            
        except Exception as e:
            _logger.error(f"❌ Error finding remote alias for project {project_remote_id}: {str(e)}")
            return None

    @staticmethod
    def link_alias_pair(env, local_alias, remote_alias):
        """Establish bidirectional linking between local and remote aliases."""
        try:
            # Update local alias with remote_id
            local_alias.with_context(skip_sync=True).write({
                'remote_id': remote_alias['id'],
                'last_sync': SyncCommon.format_date(datetime.now())
            })
            
            # Update remote alias with local_id (if remote supports it)
            try:
                RPCClient.rpc_with_context(env, 'mail.alias', 'write', 
                    [[remote_alias['id']], {'remote_id': local_alias.id}], 
                    {'skip_sync': True, 'from_sync': True})
            except Exception as e:
                _logger.warning(f"⚠️ Could not set remote_id on remote alias: {str(e)}")
            
            _logger.info(f"✅ Linked aliases: local {local_alias.id} ↔ remote {remote_alias['id']}")
            return True
            
        except Exception as e:
            _logger.error(f"❌ Error linking aliases: {str(e)}")
            return False

    @staticmethod
    def sync_alias_name(env, local_alias, remote_alias):
        """Sync alias name between local and remote aliases."""
        try:
            # Get local alias name
            local_name = getattr(local_alias, 'alias_name', '') or ''
            
            # Get remote alias name
            remote_name = remote_alias.get('alias_name', '') or ''
            
            # If local has name but remote doesn't, update remote
            if local_name and not remote_name:
                try:
                    RPCClient.rpc_with_context(env, 'mail.alias', 'write', 
                        [[remote_alias['id']], {'alias_name': local_name}], 
                        {'skip_sync': True, 'from_sync': True})
                    _logger.info(f"✅ Updated remote alias name: {local_name}")
                except Exception as e:
                    _logger.warning(f"⚠️ Could not update remote alias name: {str(e)}")
            
            # If remote has name but local doesn't, update local
            elif remote_name and not local_name:
                local_alias.with_context(skip_sync=True).write({
                    'alias_name': remote_name
                })
                _logger.info(f"✅ Updated local alias name: {remote_name}")
            
            return True
            
        except Exception as e:
            _logger.error(f"❌ Error syncing alias names: {str(e)}")
            return False

    @staticmethod
    def create_alias_for_project(env, project_remote_id, alias_name=None):
        """Create an alias on the remote server for a project."""
        try:
            # Get project model ID
            project_model = RPCClient.rpc(env, 'ir.model', 'search_read', 
                [[('model', '=', 'project.project')], ['id']])
            
            if not project_model:
                _logger.error("❌ Could not find project.project model on remote server")
                return None
            
            project_model_id = project_model[0]['id']
            
            # Prepare alias data
            alias_data = {
                'alias_name': alias_name or f'project{project_remote_id}',
                'alias_model_id': project_model_id,
                'alias_parent_thread_id': project_remote_id,
                'alias_defaults': f'{{"res_model":"project.project","res_id":{project_remote_id}}}',
                'alias_force_thread_id': project_remote_id,
            }
            
            # Create alias via RPC
            remote_alias_id = RPCClient.rpc_with_context(env, 'mail.alias', 'create', 
                [alias_data], {'skip_sync': True, 'from_sync': True})
            
            if remote_alias_id:
                _logger.info(f"✅ Created remote alias for project {project_remote_id}: {remote_alias_id}")
                return remote_alias_id
            
            return None
            
        except Exception as e:
            _logger.error(f"❌ Error creating remote alias for project {project_remote_id}: {str(e)}")
            return None

    @staticmethod
    def validate_alias_data(alias_data):
        """Validate alias data before sync."""
        required_fields = ['alias_model_id', 'alias_parent_thread_id']
        
        for field in required_fields:
            if field not in alias_data or not alias_data[field]:
                _logger.warning(f"⚠️ Missing required alias field: {field}")
                return False
        
        return True

    @staticmethod
    def get_alias_sync_vals(alias_record):
        """Prepare sync values for an alias record."""
        sync_vals = {}
        
        # Get all fields from the alias record
        for field_name, field in alias_record._fields.items():
            # Skip internal fields
            if field_name in ['id', 'create_date', 'write_date', 'create_uid', 'write_uid', 
                            'remote_id', 'last_sync', 'sync_source']:
                continue
            
            # Skip computed and related fields
            if field.compute or field.related:
                continue
            
            try:
                value = getattr(alias_record, field_name)
                
                # Handle different field types
                if field.type == 'many2one':
                    if value:
                        # For alias_model_id, use the model name
                        if field_name == 'alias_model_id':
                            sync_vals[field_name] = value.model
                        else:
                            sync_vals[field_name] = value.id
                    else:
                        sync_vals[field_name] = False
                elif field.type in ['char', 'text']:
                    sync_vals[field_name] = value or ''
                elif field.type in ['boolean', 'integer', 'float']:
                    sync_vals[field_name] = value
                elif field.type == 'datetime':
                    sync_vals[field_name] = SyncCommon.format_date(value, 'datetime')
                else:
                    sync_vals[field_name] = value
                    
            except Exception as e:
                _logger.warning(f"⚠️ Skipped alias field {field_name}: {str(e)}")
                continue
        
        return sync_vals

    @staticmethod
    def link_aliases_bidirectionally(env, project_record, project_remote_id):
        """Link Enterprise and Community aliases bidirectionally after project sync."""
        try:
            if not project_record.alias_id:
                _logger.warning(f"⚠️ Project {project_record.name} has no alias to link")
                return False
            
            # Find the remote alias that was created for the project
            remote_alias = AliasUtils.find_remote_alias(env, project_remote_id)
            
            if not remote_alias:
                _logger.warning(f"⚠️ No remote alias found for project {project_remote_id}")
                return False
            
            # Link the aliases bidirectionally
            success = AliasUtils.link_alias_pair(env, project_record.alias_id, remote_alias)
            
            if success:
                # Update both aliases with remote_id for bidirectional linking
                try:
                    # Update Enterprise alias with Community alias ID
                    project_record.alias_id.with_context(skip_sync=True).write({
                        'remote_id': remote_alias['id'],
                        'sync_source': 'local'
                    })
                    
                    # Update Community alias with Enterprise alias ID
                    RPCClient.rpc_with_context(env, 'mail.alias', 'write', 
                        [[remote_alias['id']], {
                            'remote_id': project_record.alias_id.id,
                            'sync_source': 'remote'
                        }], {'skip_sync': True, 'from_sync': True})
                    
                    _logger.info(f"✅ Successfully linked aliases bidirectionally for project {project_record.name}")
                    _logger.info(f"   Enterprise alias ID: {project_record.alias_id.id} -> Community alias ID: {remote_alias['id']}")
                    
                except Exception as e:
                    _logger.warning(f"⚠️ Could not update alias remote_ids: {str(e)}")
                
                # Sync alias names
                AliasUtils.sync_alias_name(env, project_record.alias_id, remote_alias)
            
            return success
            
        except Exception as e:
            _logger.error(f"❌ Error linking aliases bidirectionally for project {project_record.name}: {str(e)}")
            return False

    @staticmethod
    def link_community_alias_to_enterprise(env, project_record, project_remote_id):
        """Link a Community project's alias to its Enterprise counterpart."""
        try:
            if not project_record.alias_id:
                _logger.warning(f"⚠️ Project {project_record.name} has no alias to link")
                return False
            
            # Find the remote alias
            remote_alias = AliasUtils.find_remote_alias(env, project_remote_id)
            
            if not remote_alias:
                _logger.warning(f"⚠️ No remote alias found for project {project_remote_id}")
                return False
            
            # Link the aliases
            success = AliasUtils.link_alias_pair(env, project_record.alias_id, remote_alias)
            
            if success:
                # Sync alias names
                AliasUtils.sync_alias_name(env, project_record.alias_id, remote_alias)
                _logger.info(f"✅ Successfully linked alias for project {project_record.name}")
            
            return success
            
        except Exception as e:
            _logger.error(f"❌ Error linking alias for project {project_record.name}: {str(e)}")
            return False
