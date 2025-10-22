# -*- coding: utf-8 -*-
"""
Core RPC and utilities for Odoo sync connector.
Handles low-level JSON-RPC communication, request building, and response parsing.
"""

import requests
import logging
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)


class RPCClient:
    """Core RPC client for JSON-RPC communication with remote Odoo instances."""
    
    @staticmethod
    def get_config(env):
        """Get the active sync configuration."""
        try:
            config = env['sync.config'].search([('active', '=', True)], limit=1)
            if not config:
                _logger.warning("⚠️ No active sync configuration found")
                return None
            return config
        except Exception as e:
            _logger.error(f"❌ Failed to get sync config: {str(e)}")
            return None

    @staticmethod
    def rpc(env, model, method, args, timeout=10):
        """Make a basic RPC call without context."""
        config = RPCClient.get_config(env)
        if not config:
            return None
        
        # Check if sync is disabled globally due to previous failures
        if hasattr(env, '_sync_disabled') and env._sync_disabled:
            _logger.info(f"⏭️ Sync disabled globally, skipping RPC call for {model}.{method}")
            return None
        
        # _logger.info(f"🌐 Making RPC call to {config.url} for {model}.{method}")
        
        # Domain normalization only for search/search_read
        # Do NOT normalize args for 'read' (it expects [ids] or ([ids], fields))
        if args and method in ['search', 'search_read']:
            try:
                # search: args -> [domain]
                # search_read: args -> [domain] or [domain, fields]
                if isinstance(args, list):
                    if len(args) == 0:
                        pass
                    elif method == 'search':
                        # args should be [domain]
                        normalized_domain = RPCClient._normalize_domain(args[0])
                        args = [normalized_domain]
                    else:  # search_read
                        # Handle both formats: [domain, fields] and [[domain], [fields]]
                        if len(args) == 2 and isinstance(args[0], list) and isinstance(args[1], list):
                            # Format: [[domain], [fields]] - extract domain and fields
                            domain = args[0]
                            fields = args[1]
                            normalized_domain = RPCClient._normalize_domain(domain)
                            args = [normalized_domain, fields]
                        else:
                            # Format: [domain, fields] - normalize domain only
                            domain = args[0]
                            fields = args[1] if len(args) > 1 else None
                            normalized_domain = RPCClient._normalize_domain(domain)
                            args = [normalized_domain] + ([fields] if fields is not None else [])
                else:
                    # If args is a single domain object, normalize and wrap
                    normalized_domain = RPCClient._normalize_domain(args)
                    args = [normalized_domain]
            except Exception as e:
                _logger.warning(f"⚠️ Failed to normalize domain for {model}.{method}: {e}")
        
        # Special-case search_read to always use execute_kw with fields in kwargs
        if method == 'search_read':
            # Normalize args into (domain, fields)
            domain, fields = RPCClient._normalize_search_read_args(args)
            payload = {
                'jsonrpc': '2.0',
                'method': 'call',
                'params': {
                    'service': 'object',
                    'method': 'execute_kw',
                    'args': [config.database, config.uid, config.api_key, model, method, [domain]],
                    'kwargs': ({'fields': fields} if fields else {})
                },
                'id': 1,
            }
        else:
            payload = {
                'jsonrpc': '2.0',
                'method': 'call',
                'params': {
                    'service': 'object',
                    'method': 'execute',
                    'args': [config.database, config.uid, config.api_key, model, method, args]
                },
                'id': 1,
            }
        
        # Reduce log verbosity for chatty endpoints
        if model == 'project.tags' and method in ('fields_get', 'search_read'):
            _logger.debug(f"🚀 RPC Payload: {payload}")
        else:
            # _logger.info(f"🚀 RPC Payload: {payload}")
            pass
        
        # Retry logic with exponential backoff
        max_retries = 2
        for attempt in range(max_retries + 1):
            try:
                if attempt > 0:
                    # Exponential backoff: 1s, 2s
                    import time
                    backoff_time = 2 ** (attempt - 1)
                    _logger.info(f"🔄 Retry attempt {attempt}/{max_retries} after {backoff_time}s delay")
                    time.sleep(backoff_time)
                
                response = requests.post(f"{config.url}/jsonrpc", json=payload, 
                                       headers={'Content-Type': 'application/json'}, timeout=timeout)
                result = response.json()
                
                if 'error' in result:
                    error_msg = result['error'].get('data', {}).get('message', 'RPC error')
                    error_name = result['error'].get('data', {}).get('name', 'Unknown Error')
                    _logger.error(f"❌ RPC Error: {error_name} - {error_msg}")
                    
                    # Handle specific error cases gracefully
                    if "doesn't exist" in error_msg and "Object" in error_msg:
                        _logger.warning(f"⚠️ Model {model} doesn't exist on remote server, skipping sync")
                        return None
                    elif "Read timed out" in str(error_msg) or "Connection refused" in str(error_msg):
                        if attempt < max_retries:
                            _logger.warning(f"⚠️ Connection error for {model}.{method} (attempt {attempt + 1}), retrying...")
                            continue
                        else:
                            _logger.warning(f"⚠️ Connection error for {model}.{method} after {max_retries + 1} attempts")
                            # Disable sync globally for 5 minutes
                            RPCClient.disable_sync_temporarily(env, 5, f"connection error for {model}.{method}")
                            return None
                    else:
                        raise UserError(f"{error_name}: {error_msg}")
                
                # Success
                if attempt > 0:
                    _logger.info(f"✅ RPC call succeeded on attempt {attempt + 1}")
                return result.get('result')
                
            except requests.exceptions.RequestException as e:
                error_msg = str(e)
                _logger.error(f"❌ RPC request failed (attempt {attempt + 1}/{max_retries + 1}): {error_msg}")
                
                # Check if it's a timeout error
                if "timeout" in error_msg.lower() or "read timed out" in error_msg.lower():
                    if attempt < max_retries:
                        _logger.warning(f"⏰ Timeout on attempt {attempt + 1}, will retry...")
                        continue
                    else:
                        _logger.error(f"🚨 Max retries ({max_retries}) exceeded for timeout error")
                        # Disable sync temporarily on final timeout failure
                        RPCClient.disable_sync_temporarily(env, 5, f"timeout error for {model}.{method}")
                        return None
                elif "connection refused" in error_msg.lower() or "errno 111" in error_msg.lower():
                    # Connection refused - server is overloaded, disable sync immediately
                    _logger.error(f"🚨 Connection refused - server overloaded, disabling sync immediately")
                    RPCClient.disable_sync_temporarily(env, 10, f"connection refused for {model}.{method}")
                    return None
                else:
                    # Non-timeout error, don't retry
                    _logger.error(f"❌ Non-timeout error, not retrying: {error_msg}")
                    return None
        
        return None

    @staticmethod
    def rpc_with_context(env, model, method, args, context, timeout=10):
        """Make an RPC call with context."""
        config = RPCClient.get_config(env)
        if not config:
            return None
        
        # _logger.info(f"🌐 Making RPC call with context to {config.url} for {model}.{method}")
        # _logger.info(f"🔍 RPC args: {list(args)}")
        # _logger.info(f"🔍 RPC context: {context}")
        
        # Use execute_kw method with context as kwargs
        if method == 'create' and args:
            # For create: execute_kw(db, uid, password, model, 'create', [values], **context)
            create_args = args[0] if isinstance(args, list) and len(args) == 1 else args
            if not isinstance(create_args, list):
                create_args = [create_args]
            payload = {
                'jsonrpc': '2.0',
                'method': 'call',
                'params': {
                    'service': 'object',
                    'method': 'execute_kw',
                    'args': [config.database, config.uid, config.api_key, model, method, create_args],
                    'kwargs': context
                },
                'id': 1,
            }
        elif method == 'write' and len(args) == 2:
            # For write: execute_kw(db, uid, password, model, 'write', [ids, values], **context)
            payload = {
                'jsonrpc': '2.0',
                'method': 'call',
                'params': {
                    'service': 'object',
                    'method': 'execute_kw',
                    'args': [config.database, config.uid, config.api_key, model, method, [args[0], args[1]]],
                    'kwargs': context
                },
                'id': 1,
            }
        else:
            # For other methods: execute_kw(db, uid, password, model, method, args, **context)
            payload = {
                'jsonrpc': '2.0',
                'method': 'call',
                'params': {
                    'service': 'object',
                    'method': 'execute_kw',
                    'args': [config.database, config.uid, config.api_key, model, method, list(args)],
                    'kwargs': context
                },
                'id': 1,
            }
        
        # _logger.info(f"🚀 =============RPC Payload: {payload}")
        
        # Retry logic with exponential backoff
        max_retries = 2
        for attempt in range(max_retries + 1):
            try:
                if attempt > 0:
                    # Exponential backoff: 1s, 2s
                    import time
                    backoff_time = 2 ** (attempt - 1)
                    _logger.info(f"🔄 Retry attempt {attempt}/{max_retries} after {backoff_time}s delay")
                    time.sleep(backoff_time)
                
                response = requests.post(f"{config.url}/jsonrpc", json=payload, 
                                       headers={'Content-Type': 'application/json'}, timeout=timeout)
                result = response.json()
                
                if 'error' in result:
                    error_msg = result['error'].get('data', {}).get('message', 'RPC error')
                    error_name = result['error'].get('data', {}).get('name', 'Unknown Error')
                    _logger.error(f"❌ RPC Error: {error_name} - {error_msg}")
                    
                    # Check if it's a timeout error
                    if "Read timed out" in str(error_msg) or "Connection refused" in str(error_msg):
                        if attempt < max_retries:
                            _logger.warning(f"⚠️ Connection error for {model}.{method} (attempt {attempt + 1}), retrying...")
                            continue
                        else:
                            _logger.warning(f"⚠️ Connection error for {model}.{method} after {max_retries + 1} attempts")
                            raise UserError(f"{error_name}: {error_msg}")
                    else:
                        raise UserError(f"{error_name}: {error_msg}")
                
                # Success
                if attempt > 0:
                    _logger.info(f"✅ RPC call succeeded on attempt {attempt + 1}")
                return result.get('result')
                
            except requests.exceptions.RequestException as e:
                error_msg = str(e)
                _logger.error(f"❌ RPC request failed (attempt {attempt + 1}/{max_retries + 1}): {error_msg}")
                
                # Check if it's a timeout error
                if "timeout" in error_msg.lower() or "read timed out" in error_msg.lower():
                    if attempt < max_retries:
                        _logger.warning(f"⏰ Timeout on attempt {attempt + 1}, will retry...")
                        continue
                    else:
                        _logger.error(f"🚨 Max retries ({max_retries}) exceeded for timeout error")
                        raise UserError(f"RPC request failed after {max_retries + 1} attempts: {error_msg}")
                else:
                    # Non-timeout error, don't retry
                    _logger.error(f"❌ Non-timeout error, not retrying: {error_msg}")
                    raise UserError(f"RPC request failed: {error_msg}")
        
    @staticmethod
    def disable_sync_temporarily(env, duration_minutes=5, reason="connection error"):
        """Disable sync temporarily with a specific reason."""
        env._sync_disabled = True
        import time
        env._sync_disabled_until = time.time() + (duration_minutes * 60)
        env._sync_disabled_reason = reason
        _logger.warning(f"🚨 Sync disabled for {duration_minutes} minutes due to: {reason}")
    
    @staticmethod
    def check_and_re_enable_sync(env):
        """Check if sync should be re-enabled and do so if the cooldown period has expired."""
        if hasattr(env, '_sync_disabled') and env._sync_disabled:
            if hasattr(env, '_sync_disabled_until'):
                import time
                if time.time() > env._sync_disabled_until:
                    reason = getattr(env, '_sync_disabled_reason', 'unknown')
                    env._sync_disabled = False
                    delattr(env, '_sync_disabled_until')
                    delattr(env, '_sync_disabled_reason')
                    _logger.info(f"✅ Sync re-enabled after cooldown period (was disabled due to: {reason})")
                    return True
                else:
                    remaining_time = int(env._sync_disabled_until - time.time())
                    reason = getattr(env, '_sync_disabled_reason', 'unknown')
                    _logger.info(f"⏭️ Sync still disabled for {remaining_time} more seconds (reason: {reason})")
                    return False
            else:
                # If no until time is set, re-enable immediately
                env._sync_disabled = False
                _logger.info("✅ Sync re-enabled (no cooldown time set)")
                return True
        return True

    @staticmethod
    def _normalize_domain(domain):
        """Normalize domain for RPC calls to handle various input formats."""
        if not domain:
            return domain
        
        try:
            # Handle single tuple: ('field', '=', 'value') -> [('field', '=', 'value')]
            if isinstance(domain, tuple) and len(domain) == 3:
                _logger.debug(f"🔍 Normalizing single tuple domain: {domain}")
                return [domain]
            
            # Handle flat list of tuples: [('field1', '=', 'value1'), ('field2', '=', 'value2')]
            if isinstance(domain, list) and all(isinstance(item, tuple) and len(item) == 3 for item in domain):
                _logger.debug(f"🔍 Domain is already properly formatted: {domain}")
                return domain
            
            # Handle over-nested domains: [[[('field', '=', 'value')]]] -> [('field', '=', 'value')]
            if isinstance(domain, list):
                while len(domain) == 1 and isinstance(domain[0], list):
                    domain = domain[0]
                    _logger.debug(f"🔍 Unwrapping nested domain: {domain}")
                
                # If we ended up with a single tuple, wrap it in a list
                if isinstance(domain, tuple) and len(domain) == 3:
                    _logger.debug(f"🔍 Wrapping single tuple in list: {domain}")
                    return [domain]
            
            _logger.debug(f"🔍 Final normalized domain: {domain}")
            return domain
            
        except (IndexError, TypeError) as e:
            _logger.warning(f"⚠️ Error normalizing domain {domain}: {e}")
            return domain

    @staticmethod
    def _normalize_search_read_args(args):
        """Accept multiple input shapes and return (domain, fields)."""
        # Defaults
        domain, fields = [], None
        try:
            if args is None:
                return domain, fields
            # Ensure list-like
            a = list(args) if not isinstance(args, list) else args
            # Handle [[domain], [fields]]
            if len(a) == 2 and isinstance(a[0], list) and isinstance(a[1], list):
                raw_domain = a[0][0] if a[0] and isinstance(a[0][0], (list, tuple)) else (a[0] or [])
                fields = a[1]
                domain = RPCClient._normalize_domain(raw_domain)
            elif len(a) >= 2:
                domain = RPCClient._normalize_domain(a[0])
                fields = a[1]
            elif len(a) == 1:
                domain = RPCClient._normalize_domain(a[0])
            else:
                domain = []
        except Exception as e:
            _logger.warning(f"⚠️ Failed to normalize search_read args {args}: {e}")
        return domain or [], fields

    @staticmethod
    def rpc_safe(env, model, method, args, timeout=30):
        """Make a safe RPC call that returns None on error instead of raising."""
        try:
            return RPCClient.rpc(env, model, method, args, timeout)
        except Exception as e:
            _logger.warning(f"⚠️ Safe RPC call failed: {str(e)}")
            return None

    @staticmethod
    def check_remote_server_health(env):
        """Check if remote server is reachable and sync is not disabled."""
        # Check if sync is disabled globally
        if hasattr(env, '_sync_disabled') and env._sync_disabled:
            # Check if the disable period has expired
            if hasattr(env, '_sync_disabled_until'):
                import time
                if time.time() > env._sync_disabled_until:
                    env._sync_disabled = False
                    delattr(env, '_sync_disabled_until')
                    _logger.info("✅ Sync re-enabled after cooldown period")
                else:
                    _logger.info("⏭️ Sync still disabled due to previous connection errors")
                    return False
            else:
                return False
        
        # Try a simple RPC call to check connectivity
        try:
            config = RPCClient.get_config(env)
            if not config:
                return False
            
            # Simple health check - try to get database info
            result = RPCClient.rpc(env, 'ir.config_parameter', 'get_param', 
                                 'database.uuid', timeout=5)
            return result is not None
        except Exception as e:
            _logger.warning(f"⚠️ Remote server health check failed: {str(e)}")
            return False
