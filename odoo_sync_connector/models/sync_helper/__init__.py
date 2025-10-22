# -*- coding: utf-8 -*-
"""
Odoo Sync Connector - Unified facade maintaining backward compatibility.
This module provides a unified SyncHelper class that delegates to specialized submodules.
"""

import logging
from datetime import datetime

_logger = logging.getLogger(__name__)
from .base import RPCClient
from .project_sync import ProjectSync
from .task_sync import TaskSync
from .stage_sync import StageSync
from .timesheet_sync import TimesheetSync
from .user_sync import UserSync
from .partner_sync import PartnerSync
from .employee_sync import EmployeeSync
from .project_tags_sync import ProjectTagsSync
from .mail_alias_sync import MailAliasSync
from .alias_utils import AliasUtils
from .common import SyncCommon


class SyncHelper(RPCClient, ProjectSync, TaskSync, StageSync, TimesheetSync, UserSync, PartnerSync, EmployeeSync, ProjectTagsSync, MailAliasSync, AliasUtils, SyncCommon):
    """
    Unified SyncHelper class that combines all sync functionality.
    
    This class maintains backward compatibility with existing imports:
    from .sync_helper import SyncHelper
    
    All methods from the specialized classes are available through this unified interface.
    """
    
    # Static methods for backward compatibility
    @staticmethod
    def get_config(env):
        """Get the active sync configuration."""
        return RPCClient.get_config(env)
    
    @staticmethod
    def rpc(env, model, method, args, timeout=30):
        """Make a basic RPC call without context."""
        return RPCClient.rpc(env, model, method, args, timeout)
    
    @staticmethod
    def rpc_with_context(env, model, method, args, context, timeout=30):
        """Make an RPC call with context."""
        return RPCClient.rpc_with_context(env, model, method, args, context, timeout)
    
    @staticmethod
    def rpc_safe(env, model, method, args, timeout=30):
        """Make a safe RPC call that returns None on error."""
        return RPCClient.rpc_safe(env, model, method, args, timeout)
    
    @staticmethod
    def sync_create(env_or_record, record, vals):
        """Create a record remotely - delegates to appropriate sync class based on model."""
        model_name = record._name
        
        if model_name == 'project.project':
            return ProjectSync.sync_create(env_or_record, record, vals)
        elif model_name == 'project.task.type':
            return StageSync.sync_create(env_or_record, record, vals)
        elif model_name == 'project.task':
            return TaskSync.sync_create(env_or_record, record, vals)
        elif model_name == 'account.analytic.line':
            return TimesheetSync.sync_create(env_or_record, record, vals)
        elif model_name == 'res.users':
            return UserSync.sync_create(env_or_record, record, vals)
        elif model_name == 'res.partner':
            return PartnerSync.sync_create(env_or_record, record, vals)
        elif model_name == 'hr.employee':
            return EmployeeSync.sync_create(env_or_record, record, vals)
        elif model_name == 'project.tags':
            return ProjectTagsSync.sync_create(env_or_record, record, vals)
        elif model_name == 'mail.alias':
            return MailAliasSync.sync_create(env_or_record, record, vals)
        else:
            # Default to ProjectSync for backward compatibility
            return ProjectSync.sync_create(env_or_record, record, vals)
    
    @staticmethod
    def sync_update(env, record, vals):
        """Update a record remotely - delegates to appropriate sync class based on model."""
        model_name = record._name
        
        if model_name == 'project.project':
            return ProjectSync.sync_update(env, record, vals)
        elif model_name == 'project.task.type':
            return StageSync.sync_update(env, record, vals)
        elif model_name == 'project.task':
            return TaskSync.sync_update(env, record, vals)
        elif model_name == 'account.analytic.line':
            return TimesheetSync.sync_update(env, record, vals)
        elif model_name == 'res.users':
            return UserSync.sync_update(env, record, vals)
        elif model_name == 'res.partner':
            return PartnerSync.sync_update(env, record, vals)
        elif model_name == 'hr.employee':
            return EmployeeSync.sync_update(env, record, vals)
        elif model_name == 'project.tags':
            return ProjectTagsSync.sync_update(env, record, vals)
        elif model_name == 'mail.alias':
            return MailAliasSync.sync_update(env, record, vals)
        else:
            # Default to ProjectSync for backward compatibility
            return ProjectSync.sync_update(env, record, vals)
    
    @staticmethod
    def sync_delete(env, record):
        """Delete a record remotely - delegates to appropriate sync class based on model."""
        model_name = record._name
        
        if model_name == 'project.project':
            return ProjectSync.sync_delete(env, record)
        elif model_name == 'project.task.type':
            return StageSync.sync_delete(env, record)
        elif model_name == 'project.task':
            return TaskSync.sync_delete(env, record)
        elif model_name == 'account.analytic.line':
            return TimesheetSync.sync_delete(env, record)
        elif model_name == 'res.users':
            return UserSync.sync_delete(env, record)
        elif model_name == 'res.partner':
            return PartnerSync.sync_delete(env, record)
        elif model_name == 'hr.employee':
            return EmployeeSync.sync_delete(env, record)
        elif model_name == 'project.tags':
            return ProjectTagsSync.sync_delete(env, record)
        elif model_name == 'mail.alias':
            return MailAliasSync.sync_delete(env, record)
        else:
            # Default to ProjectSync for backward compatibility
            return ProjectSync.sync_delete(env, record)
    
    @staticmethod
    def _ensure_partner_exists(env, partner_record):
        """Ensure partner exists on remote server and return remote ID."""
        if not partner_record or not partner_record.exists():
            return False
        
        # If partner already has remote_id, return it
        if hasattr(partner_record, 'remote_id') and partner_record.remote_id:
            return partner_record.remote_id
        
        # Check if partner already exists on remote by name
        try:
            existing_partners = RPCClient.rpc(env, 'res.partner', 'search_read', 
                [('name', '=', partner_record.name)], ['id'])
            if existing_partners:
                remote_id = existing_partners[0]['id']
                # Update local partner with remote_id
                partner_record.with_context(skip_sync=True).write({
                    'remote_id': remote_id,
                    'sync_source': 'remote',
                    'last_sync': SyncCommon.format_date(datetime.now())
                })
                _logger.info(f"✅ Found existing partner '{partner_record.name}' on remote (ID: {remote_id})")
                return remote_id
        except Exception as e:
            _logger.warning(f"⚠️ Could not check for existing partner '{partner_record.name}': {str(e)}")
        
        # If not found, create it on remote
        try:
            # Prepare partner sync values
            partner_vals = {
                'name': partner_record.name,
                'email': partner_record.email or False,
                'phone': partner_record.phone or False,
                'mobile': partner_record.mobile or False,
                'is_company': partner_record.is_company,
                'active': partner_record.active,
                'customer_rank': partner_record.customer_rank,
                'supplier_rank': partner_record.supplier_rank,
                'sync_source': 'remote'
            }
            
            # Create partner remotely
            context = {'skip_sync': True, 'from_sync': True}
            remote_id = RPCClient.rpc_with_context(env, 'res.partner', 'create', 
                [partner_vals], context, timeout=10)
            
            if remote_id:
                # Update local partner with remote_id
                partner_record.with_context(skip_sync=True).write({
                    'remote_id': remote_id,
                    'sync_source': 'local',
                    'last_sync': SyncCommon.format_date(datetime.now())
                })
                _logger.info(f"✅ Created partner '{partner_record.name}' on remote (ID: {remote_id})")
                return remote_id
            else:
                _logger.warning(f"⚠️ Failed to create partner '{partner_record.name}' on remote")
                return partner_record.id
                
        except Exception as e:
            _logger.error(f"❌ Error syncing partner '{partner_record.name}': {str(e)}")
            return partner_record.id
    
    @staticmethod
    def _ensure_user_exists(env, user_record):
        """Ensure user exists on remote server and return remote ID."""
        if not user_record or not user_record.exists():
            return False
        
        # If user already has remote_id, return it
        if hasattr(user_record, 'remote_id') and user_record.remote_id:
            _logger.info(f"✅ User '{user_record.name}' already has remote_id: {user_record.remote_id}")
            return user_record.remote_id
        
        # Check if user already exists on remote by login
        try:
            # _logger.info(f"🔍 Searching for user '{user_record.login}' on remote server...")
            existing_users = RPCClient.rpc(env, 'res.users', 'search_read', 
                [('login', '=', user_record.login)], ['id', 'name', 'login'])
            if existing_users:
                remote_user = existing_users[0]
                remote_id = remote_user['id']
                remote_name = remote_user.get('name', 'Unknown')
                _logger.info(f"✅ Found existing user '{user_record.login}' on remote (ID: {remote_id})")
                
                # Update local user with remote_id
                user_record.with_context(skip_sync=True).write({
                    'remote_id': remote_id,
                    'sync_source': 'remote',
                    'last_sync': SyncCommon.format_date(datetime.now())
                })
                _logger.info(f"✅ Linked local user ID {user_record.id} to remote user ID {remote_id}")
                return remote_id
            else:
                _logger.info(f"❌ User '{user_record.login}' not found on remote server")
                
                # Try searching by email as fallback
                if hasattr(user_record, 'email') and user_record.email:
                    _logger.info(f"🔍 Trying fallback search by email '{user_record.email}'...")
                    try:
                        existing_users = RPCClient.rpc(env, 'res.users', 'search_read', 
                            [('email', '=', user_record.email)], ['id', 'name', 'login', 'email'])
                        if existing_users:
                            remote_user = existing_users[0]
                            remote_id = remote_user['id']
                            remote_name = remote_user.get('name', 'Unknown')
                            _logger.info(f"✅ Found existing user by email '{user_record.email}' on remote (ID: {remote_id})")
                            
                            # Update local user with remote_id
                            user_record.with_context(skip_sync=True).write({
                                'remote_id': remote_id,
                                'sync_source': 'remote',
                                'last_sync': SyncCommon.format_date(datetime.now())
                            })
                            _logger.info(f"✅ Linked local user ID {user_record.id} to remote user ID {remote_id} (by email)")
                            return remote_id
                        else:
                            _logger.info(f"❌ User with email '{user_record.email}' not found on remote server")
                    except Exception as e:
                        _logger.warning(f"⚠️ Could not check for existing user by email '{user_record.email}': {str(e)}")
        except Exception as e:
            _logger.warning(f"⚠️ Could not check for existing user '{user_record.login}': {str(e)}")
        
        # If not found, create it on remote using the proper UserSync method
        try:
            _logger.info(f"🔄 User '{user_record.login}' not found on remote, creating...")
            
            # Use the proper UserSync.sync_create method for user creation
            from .user_sync import UserSync
            remote_id = UserSync.sync_create(env, user_record, {})
            
            _logger.info(f"🔍 User creation response: {remote_id}")
            
            if remote_id:
                _logger.info(f"✅ Created user '{user_record.login}' on remote (ID: {remote_id})")
                return remote_id
            else:
                _logger.error(f"❌ Failed to create user '{user_record.login}' on remote - no remote_id returned")
                return None
                
        except Exception as e:
            _logger.error(f"❌ Error syncing user '{user_record.login}': {str(e)}")
            return None
    
    @staticmethod
    def _ensure_employee_exists(env, employee_record):
        """Ensure employee exists on remote server and return remote ID."""
        if not employee_record or not employee_record.exists():
            return False
        
        # If employee already has remote_id, return it
        if hasattr(employee_record, 'remote_id') and employee_record.remote_id:
            _logger.info(f"✅ Employee '{employee_record.name}' already has remote_id: {employee_record.remote_id}")
            return employee_record.remote_id
        
        # Check if employee already exists on remote by name or work_email
        try:
            # _logger.info(f"🔍 Searching for employee '{employee_record.name}' on remote server...")
            
            # Search by name first
            existing_employees = RPCClient.rpc(env, 'hr.employee', 'search_read', 
                [('name', '=', employee_record.name)], ['id', 'name', 'work_email'])
            
            if not existing_employees and hasattr(employee_record, 'work_email') and employee_record.work_email:
                # Try searching by work_email as fallback
                _logger.info(f"🔍 Trying fallback search by work_email '{employee_record.work_email}'...")
                existing_employees = RPCClient.rpc(env, 'hr.employee', 'search_read', 
                    [('work_email', '=', employee_record.work_email)], ['id', 'name', 'work_email'])
            
            if existing_employees:
                remote_employee = existing_employees[0]
                remote_id = remote_employee['id']
                remote_name = remote_employee.get('name', 'Unknown')
                _logger.info(f"✅ Found existing employee '{employee_record.name}' on remote (ID: {remote_id})")
                
                # Update local employee with remote_id
                employee_record.with_context(skip_sync=True).write({
                    'remote_id': remote_id,
                    'sync_source': 'remote',
                    'last_sync': SyncCommon.format_date(datetime.now())
                })
                _logger.info(f"✅ Linked local employee ID {employee_record.id} to remote employee ID {remote_id}")
                return remote_id
            else:
                _logger.info(f"❌ Employee '{employee_record.name}' not found on remote server")
                
        except Exception as e:
            _logger.warning(f"⚠️ Could not check for existing employee '{employee_record.name}': {str(e)}")
        
        # If not found, create it on remote using the proper EmployeeSync method
        try:
            _logger.info(f"🔄 Employee '{employee_record.name}' not found on remote, creating...")
            
            # Use the proper EmployeeSync.sync_create method for employee creation
            from .employee_sync import EmployeeSync
            remote_id = EmployeeSync.sync_create(env, employee_record, {})
            
            _logger.info(f"🔍 Employee creation response: {remote_id}")
            
            if remote_id:
                _logger.info(f"✅ Created employee '{employee_record.name}' on remote (ID: {remote_id})")
                return remote_id
            else:
                _logger.error(f"❌ Failed to create employee '{employee_record.name}' on remote - no remote_id returned")
                return None
                
        except Exception as e:
            _logger.error(f"❌ Error syncing employee '{employee_record.name}': {str(e)}")
            return None
    
    @staticmethod
    def link_community_alias_to_enterprise(env, project_record, project_remote_id):
        """Link a Community project's alias to its Enterprise counterpart."""
        return AliasUtils.link_community_alias_to_enterprise(env, project_record, project_remote_id)
    
    @staticmethod
    def get_odoo_edition(env):
        """Get Odoo edition with caching."""
        return SyncCommon.get_odoo_edition(env)
    
    @staticmethod
    def get_enterprise_config(env):
        """Get Enterprise config with caching."""
        return SyncCommon.get_enterprise_config(env)
    
    @staticmethod
    def get_remote_fields(env, model_name, cache_duration=300):
        """Get remote model fields with caching."""
        return SyncCommon.get_remote_fields(env, model_name, cache_duration)
    
    @staticmethod
    def format_date(value, field_type="datetime"):
        """Format date/datetime values for sync."""
        return SyncCommon.format_date(value, field_type)
    
    @staticmethod
    def parse_date(value, field_type="datetime"):
        """Parse date/datetime values from sync."""
        return SyncCommon.parse_date(value, field_type)
    
    @staticmethod
    def log_sync_operation(operation, model_name, record_id, direction="unknown"):
        """Log sync operations with consistent formatting."""
        return SyncCommon.log_sync_operation(operation, model_name, record_id, direction)
    
    @staticmethod
    def log_rpc_trace(method, model, args=None, result=None, error=None):
        """Log RPC operations with detailed tracing."""
        return SyncCommon.log_rpc_trace(method, model, args, result, error)
    
    @staticmethod
    def validate_sync_context(env):
        """Validate that sync context is appropriate."""
        return SyncCommon.validate_sync_context(env)
    
    @staticmethod
    def get_sync_lock_key(record):
        """Generate a unique lock key for sync operations."""
        return SyncCommon.get_sync_lock_key(record)
    
    @staticmethod
    def acquire_sync_lock(env, lock_key):
        """Acquire a sync lock to prevent concurrent operations."""
        return SyncCommon.acquire_sync_lock(env, lock_key)
    
    @staticmethod
    def release_sync_lock(env, lock_key):
        """Release a sync lock."""
        return SyncCommon.release_sync_lock(env, lock_key)
    
    @staticmethod
    def clear_sync_cache(env):
        """Clear all sync-related caches."""
        return SyncCommon.clear_sync_cache(env)


# Export the unified class for backward compatibility
__all__ = ['SyncHelper']
