# -*- coding: utf-8 -*-
"""
Mail Alias sync logic for Odoo sync connector.
Handles high-level sync operations for mail.alias model.
"""

import logging
from datetime import datetime
from .base import RPCClient
from .common import SyncCommon

_logger = logging.getLogger(__name__)


class MailAliasSync:
    """High-level sync operations for mail.alias model."""
    
    @staticmethod
    def sync_create(env_or_record, record, vals):
        """
        Creates the given mail alias record remotely through RPC.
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
            _logger.info(f"⏭️ Skipping sync for {record._name} '{record.alias_name}' (from_sync context - preventing loops)")
            return None
        
        # 🚨 EMERGENCY FIX: Check if this is a sync operation by looking at the record
        if hasattr(record, 'sync_source') and record.sync_source == 'remote':
            _logger.info(f"⏭️ Skipping sync for {record._name} '{record.alias_name}' (sync_source=remote - preventing loops)")
            return None
        
        # Check if sync is disabled globally due to previous failures
        if SyncCommon.is_sync_disabled():
            _logger.info(f"⏭️ Global sync disabled, skipping {record._name} ID {record.id}")
            return None
        
        # Emergency brake: Check sync count to prevent loops
        sync_key = f"{record._name}_{record.id}"
        if SyncCommon.get_sync_count(sync_key) >= 3:
            _logger.warning(f"🚨 Emergency brake: {record._name} {record.alias_name} has been synced 3 times - stopping sync to prevent loop")
            return None
        
        # Increment sync count
        SyncCommon.increment_sync_count(sync_key)
        
        try:
            # Get sync configuration
            config = RPCClient.get_config(env)
            if not config:
                _logger.warning(f"⚠️ No active sync configuration found, skipping sync for {record._name} ID {record.id}")
                return None
            
            # Prepare sync values
            if vals:
                sync_vals = MailAliasSync._prepare_sync_vals_fast(env, record, vals)
            else:
                sync_vals = MailAliasSync._prepare_sync_vals_fast(env, record)
            
            if not sync_vals:
                _logger.warning(f"⚠️ No sync values prepared for {record._name} ID {record.id}")
                return None
            
            # Preprocess sync values
            validated_vals = MailAliasSync._preprocess_sync_vals(env, record, sync_vals)
            
            # Mark record as created from remote sync
            validated_vals['sync_source'] = 'remote'
            # Remove internal sync flags that don't exist on remote model
            validated_vals.pop('_sync_operation', None)
            
            # Create record remotely
            context = {'skip_sync': True, 'from_sync': True}
            timeout = 30
            
            _logger.info(f"🚀 Creating {record._name} remotely with values: {list(validated_vals.keys())}")
            _logger.info(f"🔍 RPC context: {context}, timeout: {timeout}")
            
            remote_id = RPCClient.rpc_with_context(env, record._name, 'create', 
                [validated_vals], context, timeout=timeout)
            
            if remote_id:
                # Update local record with remote_id
                record.with_context(skip_sync=True).write({
                    'remote_id': remote_id,
                    'sync_source': 'local',
                    'last_sync': SyncCommon.format_date(datetime.now())
                })
                
                # Bidirectional linking
                MailAliasSync._link_aliases_bidirectionally(env, record, remote_id, validated_vals)
                
                _logger.info(f"✅ Created {record._name} remotely with ID {remote_id}")
                return remote_id
            else:
                _logger.warning(f"⚠️ Failed to create {record._name} remotely")
                return None
                
        except Exception as e:
            _logger.error(f"❌ Error syncing {record._name} '{record.alias_name}': {str(e)}")
            return None
    
    @staticmethod
    def sync_update(env, record, vals):
        """Update a mail alias record remotely through RPC."""
        # 🚨 CRITICAL: Prevent bidirectional sync loops - CHECK FIRST!
        if env.context.get('from_sync'):
            _logger.info(f"⏭️ Skipping sync for {record._name} '{record.alias_name}' (from_sync context - preventing loops)")
            return None
        
        # Check if record has remote_id
        if not hasattr(record, 'remote_id') or not record.remote_id:
            _logger.warning(f"⚠️ No remote_id for {record._name} ID {record.id} - skipping update")
            return None
        
        # Check if sync is disabled globally
        if SyncCommon.is_sync_disabled():
            _logger.info(f"⏭️ Global sync disabled, skipping {record._name} ID {record.id}")
            return None
        
        try:
            # Get sync configuration
            config = RPCClient.get_config(env)
            if not config:
                _logger.warning(f"⚠️ No active sync configuration found, skipping sync for {record._name} ID {record.id}")
                return None
            
            # Prepare sync values
            sync_vals = MailAliasSync._prepare_sync_vals_fast(env, record, vals)
            if not sync_vals:
                _logger.warning(f"⚠️ No sync values prepared for {record._name} ID {record.id}")
                return None
            
            # Preprocess sync values
            validated_vals = MailAliasSync._preprocess_sync_vals(env, record, sync_vals)
            
            # Update record remotely
            context = {'skip_sync': True, 'from_sync': True}
            timeout = 30
            
            _logger.info(f"🔄 Updating {record._name} remotely with values: {list(validated_vals.keys())}")
            
            result = RPCClient.rpc_with_context(env, record._name, 'write', 
                [[record.remote_id], validated_vals], context, timeout=timeout)
            
            if result:
                # Update local record with last_sync
                record.with_context(skip_sync=True).write({
                    'last_sync': SyncCommon.format_date(datetime.now())
                })
                _logger.info(f"✅ Updated {record._name} remotely (ID {record.remote_id})")
                return True
            else:
                _logger.warning(f"⚠️ Failed to update {record._name} remotely")
                return False
                
        except Exception as e:
            _logger.error(f"❌ Error syncing {record._name} '{record.alias_name}': {str(e)}")
            return False
    
    @staticmethod
    def sync_delete(env, record):
        """Delete a mail alias record remotely through RPC."""
        # Check if record has remote_id
        if not hasattr(record, 'remote_id') or not record.remote_id:
            _logger.warning(f"⚠️ No remote_id for {record._name} ID {record.id} - skipping delete")
            return None
        
        try:
            # Get sync configuration
            config = RPCClient.get_config(env)
            if not config:
                _logger.warning(f"⚠️ No active sync configuration found, skipping sync for {record._name} ID {record.id}")
                return None
            
            # Delete record remotely
            context = {'skip_sync': True, 'from_sync': True}
            timeout = 30
            
            _logger.info(f"🗑️ Deleting {record._name} remotely (ID {record.remote_id})")
            
            result = RPCClient.rpc_with_context(env, record._name, 'unlink', 
                [[record.remote_id]], context, timeout=timeout)
            
            if result:
                _logger.info(f"✅ Deleted {record._name} remotely (ID {record.remote_id})")
                return True
            else:
                _logger.warning(f"⚠️ Failed to delete {record._name} remotely")
                return False
                
        except Exception as e:
            _logger.error(f"❌ Error syncing {record._name} '{record.alias_name}': {str(e)}")
            return False
    
    @staticmethod
    def _prepare_sync_vals_fast(env, record, vals=None):
        """Prepare sync values for mail alias record."""
        try:
            # Get remote fields
            remote_fields = SyncCommon.get_remote_fields(env, record._name)
            if not remote_fields:
                _logger.warning(f"⚠️ No remote field info for {record._name}, using all fields")
                return vals or record._prepare_sync_vals()
            
            # Filter fields based on remote schema
            sync_vals = {}
            if vals:
                # Use provided vals
                for field_name, value in vals.items():
                    if field_name in remote_fields:
                        sync_vals[field_name] = value
                    else:
                        _logger.debug(f"⚠️ Skipped field {field_name}: not in remote fields")
            else:
                # Use record's _prepare_sync_vals method
                record_vals = record._prepare_sync_vals()
                for field_name, value in record_vals.items():
                    if field_name in remote_fields:
                        sync_vals[field_name] = value
                    else:
                        _logger.debug(f"⚠️ Skipped field {field_name}: not in remote fields")
            
            return sync_vals
            
        except Exception as e:
            _logger.error(f"❌ Error preparing sync vals for {record._name}: {str(e)}")
            return vals or record._prepare_sync_vals()
    
    @staticmethod
    def _preprocess_sync_vals(env, record, sync_vals):
        """Preprocess sync values for remote compatibility."""
        try:
            # Handle alias_domain_id mapping if present
            if 'alias_domain_id' in sync_vals and sync_vals['alias_domain_id']:
                domain = env['mail.alias.domain'].browse(sync_vals['alias_domain_id'])
                if hasattr(domain, 'remote_id') and domain.remote_id:
                    sync_vals['alias_domain_id'] = domain.remote_id
                else:
                    del sync_vals['alias_domain_id']
            
            # Handle alias_model_id mapping if present
            if 'alias_model_id' in sync_vals and sync_vals['alias_model_id']:
                model = env['ir.model'].browse(sync_vals['alias_model_id'])
                if hasattr(model, 'remote_id') and model.remote_id:
                    sync_vals['alias_model_id'] = model.remote_id
                else:
                    del sync_vals['alias_model_id']
            
            return sync_vals
        except Exception as e:
            _logger.error(f"❌ Failed to preprocess sync vals: {str(e)}")
            return sync_vals
    
    @staticmethod
    def _link_aliases_bidirectionally(env, local_record, remote_id, validated_vals):
        """Link mail aliases bidirectionally between local and remote."""
        try:
            # Update remote record with local metadata
            remote_sync_vals = {
                'remote_id': local_record.id,
                'sync_source': 'remote',
                'last_sync': SyncCommon.format_date(datetime.now())
            }
            
            context = {'skip_sync': True, 'from_sync': True, 'no_sync': True}
            timeout = 10
            
            _logger.info(f"🔗 Linking mail aliases bidirectionally: local {local_record.id} <-> remote {remote_id}")
            
            RPCClient.rpc_with_context(env, local_record._name, 'write', 
                [[remote_id], remote_sync_vals], context, timeout=timeout)
            
            _logger.info(f"✅ Mail aliases linked bidirectionally: local {local_record.id} <-> remote {remote_id}")
            
        except Exception as e:
            _logger.error(f"❌ Error linking mail aliases bidirectionally: {str(e)}")
            _logger.error(f"❌ Local record: {local_record.id if local_record else 'None'}")
            _logger.error(f"❌ Remote ID: {remote_id}")
            return False
