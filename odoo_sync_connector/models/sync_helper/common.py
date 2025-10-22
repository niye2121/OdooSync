# -*- coding: utf-8 -*-
"""
Shared helpers for Odoo sync connector.
Handles edition detection, schema caching, logging wrappers, and date formatting.
"""

import logging
from datetime import datetime

_logger = logging.getLogger(__name__)


class SyncCommon:
    """Common utilities and helpers for sync operations."""
    
    # Schema caches
    _FIELD_CACHE = {}
    _RECORD_CACHE = {}
    
    @staticmethod
    def get_odoo_edition(env):
        """Return 'Enterprise' or 'Community' with caching."""
        # Cache edition once per environment
        if hasattr(env, "_cached_edition"):
            return env._cached_edition
        
        _logger.info(f"🔍 Getting Odoo edition==================")
        try:
            # The official Odoo Enterprise module must exist AND be installed.
            enterprise_module = env['ir.module.module'].search([
                ('name', '=', 'web_enterprise'),
                ('state', '=', 'installed')
            ], limit=1)
            if enterprise_module:
                edition = "Enterprise"
            else:
                edition = "Community"
        except Exception:
            edition = "Community"
        
        # Cache the result
        env._cached_edition = edition
        return edition

    @staticmethod
    def get_enterprise_config(env):
        """Get Enterprise config with caching."""
        # Cache config for 5 minutes to avoid repeated database queries
        import time
        cache_key = "_cached_enterprise_config"
        cache_time_key = "_cached_enterprise_config_time"
        
        if hasattr(env, cache_key) and hasattr(env, cache_time_key):
            # Check if cache is still valid (5 minutes)
            if time.time() - env[cache_time_key] < 300:  # 5 minutes
                return env[cache_key]
        
        # Cache expired or doesn't exist, fetch fresh config
        try:
            from .base import RPCClient
            config = RPCClient.get_config(env)
            env[cache_key] = config
            env[cache_time_key] = time.time()
            return config
        except Exception:
            return None

    @staticmethod
    def get_remote_fields(env, model_name, cache_duration=300):
        """Get remote model fields with caching."""
        # Use a simple module-level cache instead of env attributes
        if not hasattr(SyncCommon, '_field_cache'):
            SyncCommon._field_cache = {}
        if not hasattr(SyncCommon, '_field_cache_times'):
            SyncCommon._field_cache_times = {}
        
        cache_key = f"{model_name}"
        
        # Check cache
        if cache_key in SyncCommon._field_cache:
            import time
            if time.time() - SyncCommon._field_cache_times.get(cache_key, 0) < cache_duration:
                return SyncCommon._field_cache[cache_key]
        
        # Fetch fresh fields (guard against failures; don't retry hammering)
        try:
            from .base import RPCClient
            fields = RPCClient.rpc(env, model_name, 'fields_get', [], timeout=5)
            if fields:
                import time
                SyncCommon._field_cache[cache_key] = fields
                SyncCommon._field_cache_times[cache_key] = time.time()
                return fields
        except Exception as e:
            _logger.warning(f"⚠️ Could not fetch fields for {model_name}: {str(e)}")
        
        return {}

    @staticmethod
    def format_date(value, field_type="datetime"):
        """Format date/datetime values for sync."""
        if not value:
            return value
        
        if hasattr(value, "strftime"):
            if field_type == "datetime":
                return value.strftime('%Y-%m-%d %H:%M:%S')
            else:  # date
                return value.strftime('%Y-%m-%d')
        
        return value

    @staticmethod
    def parse_date(value, field_type="datetime"):
        """Parse date/datetime values from sync."""
        if not value:
            return value
        
        try:
            if field_type == "datetime":
                return datetime.strptime(value, '%Y-%m-%d %H:%M:%S')
            else:  # date
                return datetime.strptime(value, '%Y-%m-%d').date()
        except (ValueError, TypeError):
            return value

    @staticmethod
    def log_sync_operation(operation, model_name, record_id, direction="unknown"):
        """Log sync operations with consistent formatting."""
        direction_emoji = {
            "local_to_remote": "📤",
            "remote_to_local": "📥", 
            "bidirectional": "🔄",
            "unknown": "🔀"
        }
        
        emoji = direction_emoji.get(direction, "🔀")
        _logger.info(f"{emoji} {operation} {model_name} ID {record_id} ({direction})")

    @staticmethod
    def log_rpc_trace(method, model, args=None, result=None, error=None):
        """Log RPC operations with detailed tracing."""
        if error:
            _logger.error(f"❌ RPC {method} failed for {model}: {error}")
        else:
            _logger.debug(f"🔍 RPC {method} for {model}: args={args}, result={result}")

    @staticmethod
    def validate_sync_context(env):
        """Validate that sync context is appropriate."""
        # Skip sync during Odoo startup/loading phase
        if env.context.get('install_mode', False) or \
           env.context.get('from_data_loading', False):
            return False
        
        # Skip if explicitly disabled
        if hasattr(env, '_sync_disabled') and env._sync_disabled:
            return False
        
        return True

    @staticmethod
    def get_sync_lock_key(record):
        """Generate a unique lock key for sync operations."""
        return f"sync_{record._name}_{record.id}"

    @staticmethod
    def acquire_sync_lock(env, lock_key):
        """Acquire a sync lock to prevent concurrent operations."""
        if not hasattr(env, '_sync_locks'):
            env._sync_locks = {}
        
        import time
        current_time = time.time()
        
        # Check if lock exists and is not expired (5 second timeout)
        if lock_key in env._sync_locks:
            lock_time = env._sync_locks[lock_key]
            if current_time - lock_time < 5:  # 5 second timeout
                return False
            else:
                # Lock expired, remove it
                del env._sync_locks[lock_key]
        
        env._sync_locks[lock_key] = current_time
        return True

    @staticmethod
    def release_sync_lock(env, lock_key):
        """Release a sync lock."""
        if hasattr(env, '_sync_locks') and lock_key in env._sync_locks:
            del env._sync_locks[lock_key]

    @staticmethod
    def clear_sync_cache(env):
        """Clear all sync-related caches."""
        cache_keys = [
            '_cached_edition',
            '_cached_enterprise_config', 
            '_cached_enterprise_config_time',
            '_sync_locks',
            '_sync_disabled'
        ]
        
        for key in cache_keys:
            if hasattr(env, key):
                delattr(env, key)
        
        # Clear field caches
        field_cache_keys = [attr for attr in dir(env) if attr.startswith('_remote_fields')]
        for key in field_cache_keys:
            if hasattr(env, key):
                delattr(env, key)
    
    @staticmethod
    def is_sync_disabled():
        """Check if sync is disabled globally."""
        # This is a static method that doesn't have access to env
        # We'll return False by default since we can't check the global state
        # The actual global sync disable check should be done in the model methods
        return False
    
    @staticmethod
    def get_sync_count(sync_key):
        """Get sync count for a given key."""
        # This is a static method that doesn't have access to env
        # We'll return 0 by default since we can't access the environment
        # The actual sync count should be managed by the model methods
        return 0
    
    @staticmethod
    def increment_sync_count(sync_key):
        """Increment sync count for a given key."""
        # This is a static method that doesn't have access to env
        # We'll do nothing by default since we can't access the environment
        # The actual sync count should be managed by the model methods
        pass
    
    @staticmethod
    def is_binary_field(value):
        """Check if a value is binary data that can't be JSON serialized."""
        return isinstance(value, bytes)
    
    @staticmethod
    def filter_binary_fields(sync_vals):
        """Filter out binary fields from sync values to prevent JSON serialization errors."""
        filtered_vals = {}
        for field_name, value in sync_vals.items():
            if SyncCommon.is_binary_field(value):
                _logger.info(f"🔧 Skipping binary field {field_name} (bytes data not JSON serializable)")
                continue
            filtered_vals[field_name] = value
        return filtered_vals
