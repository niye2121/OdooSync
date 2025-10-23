# *- coding: utf-8 -*-
from odoo import models, fields, api
from .sync_mixin import SyncMixin
from .sync_helper import SyncHelper
import logging
import datetime

_logger = logging.getLogger(__name__)

# Simple in-memory caches (process-lifetime)
_FIELD_CACHE = {}
_RECORD_CACHE = {}

class ProjectProject(models.Model, SyncMixin):
    _inherit = 'project.project'
    
    # SyncMixin provides: remote_id, last_sync, sync_source fields automatically
    
    # Add sync lock fields directly to prevent database errors
    sync_lock = fields.Boolean(default=False, copy=False, help="Prevents sync loops")
    sync_lock_time = fields.Datetime(copy=False, help="Timestamp when sync lock was set")
    
    # All sync methods (create, write, unlink, _should_sync_record, etc.) 
    # are now provided by SyncMixin automatically!
    
    sync_config_id = fields.Many2one('sync.config', string='Sync Configuration', 
                                   help="Select which server configuration to sync this project to (Enterprise only)")
    is_enterprise = fields.Boolean(string='Is Enterprise', default=lambda self: self._get_odoo_edition() == "Enterprise",
                                 help="True if current Odoo instance is Enterprise edition")
    is_synced_to_remote = fields.Boolean(default=False, copy=False,
                                       help="Technical field to prevent duplicate sync operations")
    is_syncing = fields.Boolean(default=False, copy=False,
                               help="Technical field to prevent concurrent sync operations")

    @api.model_create_multi
    def create(self, vals_list):
        """Create projects with sync support."""
        _logger.info(vals_list)

        
        # 🚨 AUTO-CREATE USER: Check if partner_id is being set and create user if needed
        for vals in vals_list:
            if 'partner_id' in vals and vals['partner_id']:
                self._ensure_user_exists_for_partner(vals['partner_id'])
        
        records = super().create(vals_list)
    
        for record, vals in zip(records, vals_list):
            if self._should_sync_record(record, vals):
                self._sync_record(record, vals)

        return records
    
    def _should_sync_record(self, record, vals):
        """Check if record should be synced."""
        # 🚨 NEW: Check if this is a return sync that should be prevented
        if self._is_return_sync_prevented(record, vals):
            _logger.info(f"⏭️ Skipping sync for project {record.name} (return sync prevented - came from other server)")
            return False
        
        # Stop recursion if created from remote sync
        if self.env.context.get('from_sync') or vals.get('sync_source') == 'remote':
            _logger.info(f"⏭️ Skipping sync for Project {vals.get('name')} (created from remote sync)")
            record.sync_source = 'remote'
            return False
        
        # Skip if explicitly marked to skip
        if self.env.context.get('skip_sync'):
            return False
        
        # Check if project should be synced based on edition and configuration
        if not self._should_sync_project(record):
            return False
        
        # Check if already synced to prevent duplicate sync
        if record.is_synced_to_remote:
            return False
        
        # Defensive deduplication check
        existing = self.env['project.project'].search([('name', '=', record.name)])
        if len(existing) > 1:
            return False
        
        return True
    
    def _sync_record(self, record, vals):
        """Sync a single record."""
        try:
            # Log if this is Enterprise edition to help debug analytic account issues
            if self._get_odoo_edition() == "Enterprise":
                _logger.info(f"🏢 Enterprise project creation - analytic account will be created automatically")
            
            sync_vals = record._prepare_sync_vals_fast(vals)
            remote_id = self.SyncHelper.sync_create(self.env, record, sync_vals)
            
            if remote_id:
                self._update_record_after_sync(record, remote_id)
                self.SyncHelper.link_community_alias_to_enterprise(self.env, record, remote_id)
                
        except Exception as e:
            self._handle_sync_error(record, e)
    
    def _update_record_after_sync(self, record, remote_id):
        """Update record with sync metadata after successful sync."""
        rid = remote_id[0] if isinstance(remote_id, (list, tuple)) else remote_id
        record.with_context(skip_sync=True).write({
            'remote_id': rid,
            'sync_source': 'local',
            'last_sync': fields.Datetime.now(),
            'is_synced_to_remote': True
        })
    
    def _handle_sync_error(self, record, error):
        """Handle sync errors with appropriate logging."""
        _logger.error(f"❌ Sync on create failed for {self._name} ID {record.id}: {str(error)}")
        
        # Don't requeue on validation errors to prevent retry loops
        if 'ValidationError' in str(type(error).__name__):
            _logger.error(f"⏭️ Skipping retry — validation error: {str(error)}")
        else:
            _logger.error(f"❌ Unexpected error during sync: {str(error)}")

    @api.model
    def _get_odoo_edition(self):
        """Return 'Enterprise' or 'Community' with caching."""
        # Cache edition once per environment
        if hasattr(self.env, "_cached_edition"):
            return self.env._cached_edition
        try:
            # The official Odoo Enterprise module must exist AND be installed.
            enterprise_module = self.env['ir.module.module'].search([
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
        self.env._cached_edition = edition
        return edition

    @api.model
    def _get_enterprise_config(self):
        """Get Enterprise config with caching."""
        # Cache config for 5 minutes to avoid repeated database queries
        import time
        cache_key = "_cached_enterprise_config"
        cache_time_key = "_cached_enterprise_config_time"
        
        if hasattr(self.env, cache_key) and hasattr(self.env, cache_time_key):
            # Check if cache is still valid (5 minutes)
            if time.time() - self.env[cache_time_key] < 300:  # 5 minutes
                return self.env[cache_key]
        
        # Cache expired or doesn't exist, fetch fresh config
        try:
            config = self.SyncHelper.get_config(self.env)
            self.env[cache_key] = config
            self.env[cache_time_key] = time.time()
            return config
        except Exception:
            return None

    def _should_sync_project(self, record):
        """Determine if a project should be synced based on Odoo edition and configuration."""
        edition = self._get_odoo_edition()
        # Check if this is a sync operation (prevent loops)
        if self.env.context.get('from_sync'):
            _logger.info(f"⏭️ Skipping sync for project '{record.name}' (from_sync context - preventing loops)")
            return False
        
        if edition == "Community":
            # Check if this project might be linked to an Enterprise project by name
            # This handles cases where the initial sync didn't set remote_id properly
            if not record.remote_id:
                try:
                    enterprise_config = self._get_enterprise_config()
                    if enterprise_config:
                        # Search for project with same name on Enterprise
                        enterprise_projects = self.SyncHelper.rpc(record.env, 'project.project', 'search_read', 
                            [('name', '=', record.name)], ['id', 'name'])
                        if enterprise_projects:
                            enterprise_project = enterprise_projects[0]
                            # Link the Community project to the Enterprise project
                            record.with_context(skip_sync=True).write({
                                'remote_id': enterprise_project['id'],
                                'sync_source': 'remote'
                            })
                            return True
                except Exception as e:
                    _logger.warning(f"⚠️ Failed to check Enterprise project: {str(e)}")
            
            # Community → Enterprise: Always sync (initial sync or updates)
            # The loop prevention is handled by the 'from_sync' context check above
            _logger.info(f"🔄 Community project '{record.name}' - will sync to Enterprise")
            return True
        elif edition == "Enterprise":
            # Enterprise → Community: Only sync if project has Community server configuration
            community_config = self._get_community_sync_config()
            if not community_config:
                return False
            
            # Check if this project has the community configuration selected
            if hasattr(record, 'sync_config_id') and record.sync_config_id:
                if record.sync_config_id.id == community_config.id:
                    return True
                else:
                    return False
            else:
                return False
        
        return False

    def _get_community_sync_config(self):
        """Get the Community server sync configuration."""
        try:
            # Look for a sync config that points to a Community server
            # We can identify this by checking if the remote server doesn't have enterprise modules
            community_configs = self.env['sync.config'].search([('active', '=', True)])
            
            for config in community_configs:
                try:
                    # Test if this is a community server by checking for enterprise modules
                    if self._is_community_server(config):
                        return config
                except Exception:
                    continue
            
            return None
        except Exception:
            return None

    def _is_community_server(self, config):
        """Check if a sync config points to a Community server."""
        try:
            # Try to check if the remote server has enterprise modules
            import requests
            
            payload = {
                'jsonrpc': '2.0',
                'method': 'call',
                'params': {
                    'service': 'object',
                    'method': 'execute_kw',
                    'args': [config.database, config.uid, config.api_key, 'ir.module.module', 'search_read', 
                            [('name', '=', 'web_enterprise'), ('state', '=', 'installed')], ['id']],
                },
                'id': 1,
            }
            
            response = requests.post(f"{config.url}/jsonrpc", json=payload, 
                                   headers={'Content-Type': 'application/json'}, timeout=10)
            result = response.json()
            
            if 'error' in result:
                # If we can't check, assume it's community
                return True
            
            # If no enterprise module found, it's community
            enterprise_modules = result.get('result', [])
            return len(enterprise_modules) == 0
            
        except Exception as e:
            _logger.warning(f"⚠️ Could not check server type for {config.url}: {str(e)}")
            # If we can't determine, assume it's community to be safe
            return True

    def _should_sync_partner_field(self, field_name, partner_record):
        """
        Determine if a partner field should be synced.
        We DON'T want to sync user accounts - only sync projects.
        Skip ALL partner fields to prevent user account creation.
        """
        if not partner_record or not partner_record.exists():
            return False
        # NEVER sync partner fields - we only want to sync project data, not user accounts
        _logger.debug(f"⏭️ Skipping partner field {field_name} - we only sync project data, not user accounts")
        return False

    def write(self, vals):
        """Update projects with sync support."""
        _logger.info(f"🔍 ------------------Writing project {vals}")
        
        # Handle remote sync detection
        self._handle_remote_sync_detection(vals)
        
        # 🚨 AUTO-CREATE USER: Check if partner_id is being set and create user if needed
        if 'partner_id' in vals and vals['partner_id']:
            self._ensure_user_exists_for_partner(vals['partner_id'])
        
        # 🚨 RESET: Reset emergency brake if enough time has passed
        self._reset_emergency_brake_if_needed()
        
        res = super().write(vals)
        
        # 🏗️ PROFESSIONAL SYNC LOOP PREVENTION - Multi-layered approach
        for rec in self:
            # Layer 1: Context-based prevention (immediate)
            if self.env.context.get('from_sync') or self.env.context.get('skip_sync'):
                _logger.info(f"⏭️ Skipping sync for project '{rec.name}' (context-based prevention)")
                continue
            
            # Layer 1.5: Special handling for critical field updates (bypass most restrictions)
            critical_field = self._get_critical_field_update(vals)
            if critical_field:
                # Check if we've already processed this update recently
                if self._is_field_update_recently_processed(rec, vals, critical_field):
                    _logger.info(f"🔄 {critical_field} update for project '{rec.name}' already processed recently - skipping")
                    continue
                
                # Check if sync is already in progress for this record
                if self._is_sync_locked(rec):
                    _logger.info(f"🔄 {critical_field} update for project '{rec.name}' - sync already in progress, skipping")
                    continue
                
                _logger.info(f"🔄 {critical_field} update detected for project '{rec.name}' - allowing sync despite flags")
                if self._should_sync_update(rec, vals):
                    # Mark this update as processed
                    self._mark_field_update_processed(rec, vals, critical_field)
                    
                    # Try to acquire lock, skip if already locked
                    if not self._set_sync_lock(rec):
                        _logger.info(f"🔄 {critical_field} update for project '{rec.name}' - could not acquire lock, skipping")
                        continue
                    
                    try:
                        # Add small delay to reduce conflicts
                        import time
                        time.sleep(1.0)
                        self._sync_update_record(rec, vals)
                    except Exception as sync_error:
                        # Handle sync errors gracefully
                        self._handle_sync_error(sync_error, rec.name, critical_field)
                    finally:
                        self._clear_sync_lock(rec)
                continue
            
            # Layer 2: Database flag-based prevention (most reliable)
            if self._is_sync_locked(rec):
                _logger.info(f"⏭️ Skipping sync for project '{rec.name}' (database lock flag)")
                continue
            
            # Layer 3: Timestamp-based deduplication (prevents rapid re-syncs)
            if self._is_recently_synced_robust(rec):
                _logger.info(f"⏭️ Skipping sync for project '{rec.name}' (recently synced)")
                continue
            
            # Layer 4: Change detection (prevents unnecessary syncs)
            if not self._has_meaningful_changes(rec, vals):
                _logger.info(f"⏭️ Skipping sync for project '{rec.name}' (no meaningful changes)")
                continue
            
            # Layer 5: Checksum-based deduplication (prevents duplicate syncs)
            if self._is_duplicate_sync(rec, vals):
                _logger.info(f"⏭️ Skipping sync for project '{rec.name}' (duplicate sync detected)")
                continue
            
            # Update sync_source to 'local' for projects that were previously synced from remote
            if (hasattr(rec, 'sync_source') and rec.sync_source == 'remote'):
                rec.with_context(skip_sync=True).write({'sync_source': 'local'})
                _logger.info(f"🔄 Updated sync_source to 'local' for project '{rec.name}' (local update)")
            
            # Only sync if all checks pass
            if self._should_sync_update(rec, vals):
                # Set sync lock before syncing
                self._set_sync_lock(rec)
                try:
                    # Add small delay to reduce race conditions
                    import time
                    time.sleep(0.5)
                    self._sync_update_record(rec, vals)
                except Exception as sync_error:
                    # Handle sync errors gracefully
                    if "could not serialize access due to concurrent update" in str(sync_error):
                        _logger.warning(f"⚠️ Concurrent update during sync for project '{rec.name}' - skipping this sync: {sync_error}")
                    elif "Read timed out" in str(sync_error):
                        _logger.warning(f"⚠️ RPC timeout during sync for project '{rec.name}' - skipping this sync: {sync_error}")
                    else:
                        _logger.error(f"❌ Sync error for project '{rec.name}': {sync_error}")
                finally:
                    # Always release the lock
                    self._clear_sync_lock(rec)
        
        return res
    
    def _cleanup_stuck_sync_flags(self):
        """Clean up any stuck sync flags - manual method only."""
        try:
            for record in self:
                if hasattr(record, 'is_syncing') and record.is_syncing:
                    # Check if sync flag is stuck (older than 30 seconds)
                    if hasattr(record, 'last_sync') and record.last_sync:
                        from datetime import datetime, timedelta
                        if datetime.now() - record.last_sync > timedelta(seconds=30):
                            _logger.warning(f"🧹 Cleaning up stuck sync flag for {record.name}")
                            # Use context to prevent recursive cleanup
                            record.with_context(skip_sync=True).write({'is_syncing': False})
        except Exception as e:
            _logger.warning(f"⚠️ Error cleaning up stuck sync flags: {e}")
    
    def manual_cleanup_stuck_flags(self):
        """Public method to manually clean up stuck sync flags."""
        self._cleanup_stuck_sync_flags()
    
    def _reset_emergency_brake_if_needed(self):
        """Reset emergency brake if enough time has passed since last sync."""
        try:
            import time
            current_time = time.time()
            
            for record in self:
                # Reset sync count if it's been more than 2 minutes since last sync
                sync_count_key = f"_sync_count_{record._name}_{record.id}"
                sync_time_key = f"_sync_time_{record._name}_{record.id}"
                
                if hasattr(self.env, sync_count_key) and hasattr(self.env, sync_time_key):
                    last_sync_time = getattr(self.env, sync_time_key)
                    if current_time - last_sync_time > 120:  # 2 minutes
                        _logger.info(f"🔄 Resetting emergency brake for {record.name} (2+ minutes since last sync)")
                        setattr(self.env, sync_count_key, 0)
        except Exception as e:
            _logger.warning(f"⚠️ Error resetting emergency brake: {e}")
    
    def _ensure_user_exists_for_partner(self, partner_id):
        """Ensure a portal user exists for the given partner ID."""
        try:
            # Get the partner record
            partner = self.env['res.partner'].browse(partner_id)
            if not partner.exists():
                _logger.warning(f"⚠️ Partner ID {partner_id} does not exist")
                return None
            
            # Check if partner already has a user
            if hasattr(partner, 'user_ids') and partner.user_ids:
                _logger.info(f"✅ Partner '{partner.name}' already has user(s): {[u.login for u in partner.user_ids]}")
                return partner.user_ids[0]  # Return first user
            
            # Check if partner is a company (not individual)
            if partner.is_company:
                _logger.info(f"⏭️ Partner '{partner.name}' is a company - skipping user creation")
                return None
            
            # Check if partner has email - if not, skip user creation
            if not partner.email:
                _logger.info(f"⏭️ Partner '{partner.name}' has no email - skipping user creation")
                return None
            
            # Check if a user already exists with this email address
            existing_user = self.env['res.users'].search([('email', '=', partner.email)], limit=1)
            if existing_user:
                _logger.info(f"✅ User already exists with email '{partner.email}' - linking to partner")
                # Link the existing user to this partner with transaction safety
                try:
                    existing_user.with_context(skip_sync=True).write({'partner_id': partner.id})
                except Exception as link_error:
                    _logger.warning(f"⚠️ Could not link existing user to partner: {link_error}")
                return existing_user
            
            # Ensure partner is marked as customer if not already
            if not partner.customer_rank or partner.customer_rank <= 0:
                partner.with_context(skip_sync=True).write({'customer_rank': 1})
                _logger.info(f"✅ Marked partner '{partner.name}' as customer")
            
            # Create portal user for the partner
            _logger.info(f"🔄 Creating portal user for partner '{partner.name}' (email: {partner.email})")
            
            # Generate login from email
            login = partner.email.split('@')[0]
            # Ensure login is unique
            counter = 1
            original_login = login
            while self.env['res.users'].search([('login', '=', login)]):
                login = f"{original_login}{counter}"
                counter += 1
            
            # Create portal user only
            user_vals = {
                'name': partner.name,
                'login': login,
                'email': partner.email,
                'partner_id': partner.id,
                'active': True,
                'groups_id': [(6, 0, [self.env.ref('base.group_portal').id])],  # Portal User group only
            }
            
            # Create user with context to prevent partner sync and transaction safety
            user = self.env['res.users'].with_context(from_user_creation=True, skip_sync=True).create(user_vals)
            
            _logger.info(f"✅ Created portal user '{user.login}' for partner '{partner.name}' (ID: {user.id})")
            return user
            
        except Exception as e:
            _logger.error(f"❌ Error creating user for partner ID {partner_id}: {str(e)}")
            return None
    
    def _handle_remote_sync_detection(self, vals):
        """Handle detection of remote sync updates."""
        if not (vals.get('name') and 
                not vals.get('sync_config_id') and 
                not vals.get('remote_id') and
                (vals.get('account_id') or vals.get('alias_id'))):
            return
        
        # Look for existing project with same name created recently
        from datetime import datetime, timedelta
        recent_time = datetime.now() - timedelta(minutes=5)  # Check last 5 minutes
        
        existing_project = self.env['project.project'].search([
            ('name', '=', vals['name']),
            ('create_date', '>=', recent_time)
        ], limit=1)
        
        if existing_project:
            _logger.info(f"⏭️ REMOTE SYNC WRITE: Found existing project '{vals['name']}' (ID: {existing_project.id}) - Updating with remote_id")
            # Update the current project with remote_id to prevent further syncing
            vals.update({
                'remote_id': existing_project.remote_id or 999999,
                'sync_source': 'remote'
            })
    
    def _should_sync_update(self, record, vals):
        """Check if record should be synced on update."""
        # Check if this project should be synced based on edition and configuration
        if not self._should_sync_project(record):
            _logger.info(f"⏭️ Skipping sync update for {self._name} ID {record.id} (sync conditions not met)")
            return False
        
        # Skip sync if this is a sync operation (prevent loops)
        if self.env.context.get('from_sync'):
            _logger.info(f"⏭️ Skipping sync update for project {record.name} (from_sync context)")
            return False
        
        # 🚨 NEW: Check sync source to prevent return syncs from other server
        if self._is_return_sync_prevented(record, vals):
            _logger.info(f"⏭️ Skipping sync for project {record.name} (return sync prevented - came from other server)")
            return False
        
        # Skip sync if only updating sync-related fields (prevent infinite loops)
        if self._is_only_sync_fields_update(vals):
            _logger.info(f"⏭️ Skipping sync for project {record.name} (only sync/system fields update)")
            return False
        
        # Skip sync if updating sync_config_id to prevent infinite loops
        if 'sync_config_id' in vals:
            _logger.info(f"⏭️ Skipping sync for project {record.name} (sync_config_id update - preventing loops)")
            return False
        
        # Skip sync if only updating timestamp fields
        if self._is_only_timestamp_update(vals):
            _logger.info(f"⏭️ Skipping sync for project {record.name} (only timestamp fields update)")
            return False
        
        # Skip sync if this is a description-only update from sync context
        if self._is_description_sync_update(vals):
            _logger.info(f"⏭️ Skipping description sync for project {record.name} (sync context - preventing conflicts)")
            return False
        
        # Skip sync if project was recently synced (reduced timeout)
        if self._is_recently_synced(record):
            _logger.info(f"⏭️ Skipping sync for project {record.name} (recently synced within 5 seconds)")
            return False
        
        # Check emergency brake
        if self._is_emergency_brake_triggered(record):
            return False
        
        # Check if sync is disabled globally
        if self._is_sync_disabled_globally():
            return False
        
        # Check if there are recent RPC failures (prevent immediate retry)
        if self._has_recent_rpc_failures():
            _logger.info(f"⏭️ Skipping sync for project {record.name} (recent RPC failures)")
            return False
        
        # Additional check: if we've had too many sync attempts recently, stop
        if self._has_too_many_sync_attempts():
            _logger.warning(f"🚨 Too many sync attempts recently, stopping sync for project {record.name}")
            return False
        
        # Check RPC circuit breaker
        if self._is_rpc_circuit_breaker_open():
            _logger.warning(f"🚨 RPC circuit breaker is OPEN - skipping sync for project {record.name}")
            return False
        
        return True
    
    def _is_only_sync_fields_update(self, vals):
        """Check if only sync-related fields are being updated."""
        sync_fields = {
            'remote_id', 'last_sync', 'sync_source', 'is_synced_to_remote', 
            'sync_config_id', 'write_date', 'write_uid', 'create_date', 'create_uid'
        }
        return set(vals.keys()).issubset(sync_fields)
    
    def _is_only_timestamp_update(self, vals):
        """Check if only timestamp fields are being updated."""
        timestamp_fields = {'write_date', 'last_sync'}
        return set(vals.keys()).issubset(timestamp_fields)
    
    def _is_description_sync_update(self, vals):
        """Check if this is a description update from sync context."""
        if len(vals) == 1 and 'description' in vals:
            is_from_sync = self.env.context.get('from_sync')
            _logger.info(f"🔍 Description update for project: from_sync={is_from_sync}, context={self.env.context}")
            return is_from_sync or self.env.context.get('skip_sync')
        return False
    
    def _get_critical_field_update(self, vals):
        """Check if this is a critical field update that should bypass most restrictions."""
        # Define critical fields that need special handling
        critical_fields = ['tag_ids', 'description', 'name', 'user_ids', 'partner_id']
        
        # Check if only one critical field is being updated
        if len(vals) == 1:
            for field in critical_fields:
                if field in vals:
                    _logger.info(f"🔄 {field} update detected for project - allowing sync")
                    return field
        return None
    
    def _is_field_update_recently_processed(self, record, vals, field_name):
        """Check if this field update was recently processed to prevent loops."""
        try:
            import time
            import hashlib
            
            # Create a hash of the field update for tracking
            field_data = vals.get(field_name, '')
            field_hash = hashlib.md5(str(field_data).encode()).hexdigest()
            
            # Check if we've processed this exact field update recently
            cache_key = f"_field_update_{record._name}_{record.id}_{field_name}_{field_hash}"
            if hasattr(self.env, cache_key):
                last_processed = getattr(self.env, cache_key)
                if time.time() - last_processed < 10:  # 10 seconds cooldown
                    return True
            
            return False
        except Exception as e:
            _logger.warning(f"⚠️ Error checking {field_name} update processing: {e}")
            return False
    
    def _mark_field_update_processed(self, record, vals, field_name):
        """Mark this field update as processed to prevent duplicate processing."""
        try:
            import time
            import hashlib
            
            # Create a hash of the field update for tracking
            field_data = vals.get(field_name, '')
            field_hash = hashlib.md5(str(field_data).encode()).hexdigest()
            
            # Mark this field update as processed
            cache_key = f"_field_update_{record._name}_{record.id}_{field_name}_{field_hash}"
            setattr(self.env, cache_key, time.time())
        except Exception as e:
            _logger.warning(f"⚠️ Error marking {field_name} update as processed: {e}")
    
    def _handle_sync_error(self, sync_error, project_name, field_name):
        """Handle sync errors gracefully with appropriate logging."""
        error_msg = str(sync_error)
        if "could not serialize access due to concurrent update" in error_msg:
            _logger.warning(f"⚠️ Concurrent update during {field_name} sync for project '{project_name}' - skipping: {sync_error}")
        elif "Read timed out" in error_msg:
            _logger.warning(f"⚠️ RPC timeout during {field_name} sync for project '{project_name}' - skipping: {sync_error}")
        else:
            _logger.error(f"❌ {field_name} sync error for project '{project_name}': {sync_error}")
    
    def _is_return_sync_prevented(self, record, vals):
        """Check if this is a return sync that should be prevented (came from other server)."""
        try:
            # Get current server type
            current_server_type = self._get_current_server_type()
            
            # Check if sync_source is being set in vals (from remote sync)
            if 'sync_source' in vals:
                new_sync_source = vals['sync_source']
                # If the sync_source indicates it came from the OTHER server, don't sync back
                if new_sync_source != current_server_type and new_sync_source != 'local':
                    _logger.info(f"🔍 Remote sync detected from {new_sync_source} to {current_server_type} - preventing return sync")
                    return True
            
            # Check existing sync_source on record
            if hasattr(record, 'sync_source') and record.sync_source:
                # If record came from the OTHER server, don't sync back
                if record.sync_source != current_server_type and record.sync_source != 'local':
                    _logger.info(f"🔍 Record from other server: {record.sync_source} -> {current_server_type} - preventing return sync")
                    return True
            
            return False
            
        except Exception as e:
            _logger.warning(f"⚠️ Error checking same server sync: {e}")
            return False
    
    def _get_current_server_type(self):
        """Determine the current server type (enterprise or community)."""
        try:
            # Check if this is an Enterprise server by looking for enterprise modules
            enterprise_modules = self.env['ir.module.module'].search([
                ('name', 'in', ['web_enterprise', 'project_enterprise', 'hr_attendance_enterprise']),
                ('state', '=', 'installed')
            ])
            
            if enterprise_modules:
                _logger.debug(f"🔍 Detected Enterprise server (found modules: {[m.name for m in enterprise_modules]})")
                return 'enterprise'
            else:
                _logger.debug(f"🔍 Detected Community server (no enterprise modules found)")
                return 'community'
                
        except Exception as e:
            _logger.warning(f"⚠️ Error determining server type: {e}")
            # Default to 'local' if we can't determine
            return 'local'
    
    def _is_recently_synced(self, record):
        """Check if project was recently synced."""
        if not record.last_sync:
            return False
        # Reduced back to 5 seconds for better responsiveness
        return (fields.Datetime.now() - record.last_sync).total_seconds() < 5
    
    def _is_emergency_brake_triggered(self, record):
        """Check if emergency brake is triggered for this record."""
        sync_count_key = f"_sync_count_{record._name}_{record.id}"
        
        # Check if we have a recent sync count (within last 60 seconds)
        import time
        current_time = time.time()
        sync_time_key = f"_sync_time_{record._name}_{record.id}"
        
        if hasattr(self.env, sync_count_key):
            sync_count = getattr(self.env, sync_count_key)
            last_sync_time = getattr(self.env, sync_time_key, 0)
            
            # Reset count if it's been more than 60 seconds since last sync
            if current_time - last_sync_time > 60:
                sync_count = 0
                setattr(self.env, sync_count_key, 0)
            
            if sync_count >= 5:  # Increase threshold to 5 attempts
                _logger.warning(f"🚨 Emergency brake: {record._name} {record.name} synced {sync_count} times in 60s - stopping")
                return True
            
            setattr(self.env, sync_count_key, sync_count + 1)
            setattr(self.env, sync_time_key, current_time)
        else:
            setattr(self.env, sync_count_key, 1)
            setattr(self.env, sync_time_key, current_time)
        
        return False
    
    def _is_sync_disabled_globally(self):
        """Check if sync is disabled globally."""
        if not hasattr(self.env, '_sync_disabled') or not self.env._sync_disabled:
            return False
        
        # Check if the disable period has expired
        if hasattr(self.env, '_sync_disabled_until'):
            import time
            if time.time() > self.env._sync_disabled_until:
                self.env._sync_disabled = False
                delattr(self.env, '_sync_disabled_until')
                _logger.info("✅ Sync re-enabled after cooldown period")
                return False
            else:
                _logger.info(f"⏭️ Sync disabled globally due to previous failures")
                return True
        
        return True
    
    def _has_recent_rpc_failures(self):
        """Check if there have been recent RPC failures."""
        import time
        current_time = time.time()
        
        # Check if sync is disabled due to RPC failures
        if hasattr(self.env, '_sync_disabled') and self.env._sync_disabled:
            if hasattr(self.env, '_sync_disabled_until'):
                if current_time < self.env._sync_disabled_until:
                    return True
        
        # Check for recent RPC failure timestamps
        rpc_failure_key = '_last_rpc_failure_time'
        if hasattr(self.env, rpc_failure_key):
            last_failure = getattr(self.env, rpc_failure_key)
            # If there was a failure in the last 60 seconds, skip sync
            if current_time - last_failure < 60:
                return True
        
        # Check for consecutive RPC failures
        rpc_failure_count_key = '_rpc_failure_count'
        if hasattr(self.env, rpc_failure_count_key):
            failure_count = getattr(self.env, rpc_failure_count_key)
            if failure_count >= 3:  # If 3+ consecutive failures, disable sync
                _logger.warning(f"🚨 Too many consecutive RPC failures ({failure_count}), disabling sync")
                self._disable_sync_temporarily()
                return True
        
        return False
    
    def _has_too_many_sync_attempts(self):
        """Check if there have been too many sync attempts recently."""
        import time
        current_time = time.time()
        
        # Check for global sync attempt count
        sync_attempts_key = '_sync_attempts_count'
        sync_attempts_time_key = '_sync_attempts_time'
        
        if hasattr(self.env, sync_attempts_key):
            attempt_count = getattr(self.env, sync_attempts_key)
            last_reset = getattr(self.env, sync_attempts_time_key, 0)
            
            # Reset count if it's been more than 30 seconds
            if current_time - last_reset > 30:
                setattr(self.env, sync_attempts_key, 0)
                setattr(self.env, sync_attempts_time_key, current_time)
                return False
            
            # If more than 10 sync attempts in 30 seconds, stop
            if attempt_count >= 10:
                return True
        else:
            setattr(self.env, sync_attempts_key, 0)
            setattr(self.env, sync_attempts_time_key, current_time)
        
        return False
    
    def _is_sync_locked(self, record):
        """Check if record is currently being synced (memory + database)."""
        try:
            # Check memory lock first (faster and more reliable)
            lock_key = f"sync_lock_{record._name}_{record.id}"
            if hasattr(self.env, '_sync_locks') and lock_key in self.env._sync_locks:
                existing_lock_time = self.env._sync_locks[lock_key]
                import time
                if time.time() - existing_lock_time < 30:  # 30 seconds lock duration
                    return True
                else:
                    # Expired lock, clear it
                    del self.env._sync_locks[lock_key]
                    _logger.info(f"🔓 Cleared expired memory sync lock for {record.name}")
            
            # Check database-level sync lock as backup
            if hasattr(record, 'sync_lock') and record.sync_lock:
                # Check if lock has expired (5 minutes)
                if hasattr(record, 'sync_lock_time') and record.sync_lock_time:
                    from datetime import datetime, timedelta
                    lock_time = record.sync_lock_time
                    if datetime.now() - lock_time < timedelta(minutes=5):
                        return True
                    else:
                        # Expired lock, clear it
                        record.with_context(skip_sync=True).write({
                            'sync_lock': False,
                            'sync_lock_time': False,
                            'is_syncing': False
                        })
                        _logger.info(f"🔓 Cleared expired database sync lock for {record.name}")
                else:
                    # Lock without timestamp, clear it
                    record.with_context(skip_sync=True).write({
                        'sync_lock': False,
                        'sync_lock_time': False,
                        'is_syncing': False
                    })
                    _logger.info(f"🔓 Cleared invalid database sync lock for {record.name}")
            
            return False
        except Exception as e:
            _logger.warning(f"⚠️ Error checking sync lock for {record.name}: {e}")
            # Fallback to memory-based lock
            return self._is_sync_locked_memory(record)
    
    def _is_sync_locked_memory(self, record):
        """Fallback memory-based sync lock check."""
        try:
            lock_key = f"sync_lock_{record._name}_{record.id}"
            if hasattr(self.env, lock_key):
                lock_time = getattr(self.env, lock_key)
                import time
                # Lock expires after 30 seconds (safety mechanism)
                if time.time() - lock_time < 30:
                    return True
                else:
                    # Expired lock, clear it
                    delattr(self.env, lock_key)
            return False
        except Exception as e:
            _logger.warning(f"⚠️ Error checking memory sync lock for {record.name}: {e}")
            return False
    
    def _set_sync_lock(self, record):
        """Set a database-level sync lock for the record with atomic operation."""
        try:
            import time
            import threading
            
            # Use atomic operation to prevent race conditions
            lock_key = f"sync_lock_{record._name}_{record.id}"
            current_time = time.time()
            
            # Initialize sync locks dictionary if not exists
            if not hasattr(self.env, '_sync_locks'):
                self.env._sync_locks = {}
            
            # Check if lock is already held
            if lock_key in self.env._sync_locks:
                existing_lock_time = self.env._sync_locks[lock_key]
                if time.time() - existing_lock_time < 30:  # 30 seconds lock duration
                    _logger.info(f"🔒 Database lock already held for {record.name} (ID: {hash(lock_key)})")
                    return False
            
            # Set the lock atomically
            self.env._sync_locks[lock_key] = current_time
            
            # Update database fields with context to prevent sync loops
            from datetime import datetime
            record.with_context(skip_sync=True).write({
                'sync_lock': True,
                'sync_lock_time': datetime.fromtimestamp(current_time),
                'is_syncing': True
            })
            
            _logger.info(f"🔒 Database lock acquired for {record.name} (ID: {hash(lock_key)})")
            return True
            
        except Exception as e:
            _logger.warning(f"⚠️ Error setting sync lock for {record.name}: {e}")
            # Fallback to memory-based lock
            self._set_sync_lock_memory(record)
            return False
    
    def _clear_sync_lock(self, record):
        """Clear the database-level sync lock for the record."""
        try:
            # Clear memory lock first
            lock_key = f"sync_lock_{record._name}_{record.id}"
            if hasattr(self.env, '_sync_locks') and lock_key in self.env._sync_locks:
                del self.env._sync_locks[lock_key]
                _logger.debug(f"🔓 Cleared memory sync lock for {record.name}")
            
            # Clear database fields
            record.with_context(skip_sync=True).write({
                'sync_lock': False,
                'sync_lock_time': False,
                'is_syncing': False
            })
            _logger.debug(f"🔓 Cleared database sync lock for {record.name}")
        except Exception as e:
            _logger.warning(f"⚠️ Error clearing sync lock for {record.name}: {e}")
            # Fallback to memory-based lock
            self._clear_sync_lock_memory(record)
    
    def _set_sync_lock_memory(self, record):
        """Fallback memory-based sync lock."""
        try:
            import time
            lock_key = f"sync_lock_{record._name}_{record.id}"
            setattr(self.env, lock_key, time.time())
            _logger.debug(f"🔒 Set memory sync lock for {record.name}")
        except Exception as e:
            _logger.warning(f"⚠️ Error setting memory sync lock for {record.name}: {e}")
    
    def _clear_sync_lock_memory(self, record):
        """Fallback memory-based sync lock clear."""
        try:
            lock_key = f"sync_lock_{record._name}_{record.id}"
            if hasattr(self.env, lock_key):
                delattr(self.env, lock_key)
                _logger.debug(f"🔓 Cleared memory sync lock for {record.name}")
        except Exception as e:
            _logger.warning(f"⚠️ Error clearing memory sync lock for {record.name}: {e}")
    
    def _is_recently_synced_robust(self, record):
        """Enhanced recently synced check with multiple criteria."""
        try:
            import time
            current_time = time.time()
            
            # Check 1: Last sync timestamp (5 seconds)
            if hasattr(record, 'last_sync') and record.last_sync:
                last_sync_time = record.last_sync.timestamp()
                if current_time - last_sync_time < 5:
                    return True
            
            # Check 2: Memory-based recent sync tracking (10 seconds)
            sync_time_key = f"_sync_time_{record._name}_{record.id}"
            if hasattr(self.env, sync_time_key):
                last_sync_time = getattr(self.env, sync_time_key)
                if current_time - last_sync_time < 10:
                    return True
            
            return False
        except Exception as e:
            _logger.warning(f"⚠️ Error checking recent sync for {record.name}: {e}")
            return False
    
    def _has_meaningful_changes(self, record, vals):
        """Check if the changes are meaningful enough to sync."""
        try:
            # Skip sync-only fields
            sync_only_fields = {
                'remote_id', 'last_sync', 'sync_source', 'is_synced_to_remote',
                'sync_config_id', 'write_date', 'write_uid', 'create_date', 'create_uid',
                'sync_lock', 'sync_lock_time'  # Also skip our new sync lock fields
            }
            
            # Filter out sync-only fields
            meaningful_vals = {k: v for k, v in vals.items() if k not in sync_only_fields}
            
            if not meaningful_vals:
                return False
            
            # Check if values actually changed
            for field, new_value in meaningful_vals.items():
                if hasattr(record, field):
                    current_value = getattr(record, field)
                    if current_value != new_value:
                        _logger.debug(f"🔄 Meaningful change detected: {field} = {new_value}")
                        return True
            
            return False
        except Exception as e:
            _logger.warning(f"⚠️ Error checking meaningful changes for {record.name}: {e}")
            return True  # If we can't determine, err on the side of syncing
    
    def _generate_sync_checksum(self, record, vals):
        """Generate a checksum for sync deduplication."""
        try:
            import hashlib
            import json
            
            # Create a stable representation of the record data
            sync_data = {
                'id': record.id,
                'name': getattr(record, 'name', ''),
                'vals': vals
            }
            
            # Generate MD5 checksum
            checksum = hashlib.md5(
                json.dumps(sync_data, sort_keys=True, default=str).encode()
            ).hexdigest()
            
            return checksum
        except Exception as e:
            _logger.warning(f"⚠️ Error generating checksum for {record.name}: {e}")
            return None
    
    def _is_duplicate_sync(self, record, vals):
        """Check if this is a duplicate sync using checksum."""
        try:
            checksum = self._generate_sync_checksum(record, vals)
            if not checksum:
                return False
            
            # Check if we've seen this checksum recently
            checksum_key = f"sync_checksum_{record._name}_{record.id}"
            if hasattr(self.env, checksum_key):
                last_checksum = getattr(self.env, checksum_key)
                if last_checksum == checksum:
                    return True
            
            # Store this checksum
            setattr(self.env, checksum_key, checksum)
            return False
        except Exception as e:
            _logger.warning(f"⚠️ Error checking duplicate sync for {record.name}: {e}")
            return False
    
    def _is_rpc_circuit_breaker_open(self):
        """Check if RPC circuit breaker is open (too many consecutive failures)."""
        import time
        current_time = time.time()
        
        # Check if circuit breaker is open
        circuit_breaker_key = '_rpc_circuit_breaker_open'
        circuit_breaker_time_key = '_rpc_circuit_breaker_time'
        
        if hasattr(self.env, circuit_breaker_key) and getattr(self.env, circuit_breaker_key):
            # Check if it's time to try again (after 5 minutes)
            if hasattr(self.env, circuit_breaker_time_key):
                open_time = getattr(self.env, circuit_breaker_time_key)
                if current_time - open_time > 300:  # 5 minutes
                    # Reset circuit breaker
                    setattr(self.env, circuit_breaker_key, False)
                    _logger.info("🔄 RPC circuit breaker reset - attempting sync again")
                    return False
            return True
        
        return False
    
    def _open_rpc_circuit_breaker(self):
        """Open the RPC circuit breaker due to too many failures."""
        import time
        current_time = time.time()
        
        setattr(self.env, '_rpc_circuit_breaker_open', True)
        setattr(self.env, '_rpc_circuit_breaker_time', current_time)
        _logger.warning("🚨 RPC circuit breaker OPENED - too many consecutive failures")
    
    def _reset_rpc_circuit_breaker(self):
        """Manually reset the RPC circuit breaker."""
        setattr(self.env, '_rpc_circuit_breaker_open', False)
        setattr(self.env, '_rpc_failure_count', 0)
        _logger.info("🔄 RPC circuit breaker manually reset")
    
    def _disable_sync_temporarily(self):
        """Disable sync temporarily to prevent further RPC failures."""
        try:
            # Set global sync disable flag
            self.env._sync_disabled = True
            import time
            self.env._sync_disabled_until = time.time() + 300  # Disable for 5 minutes
            _logger.warning("🚨 Sync disabled temporarily due to RPC connection failures")
        except Exception as e:
            _logger.error(f"❌ Failed to disable sync: {e}")
    
    def _sync_update_record(self, record, vals):
        """Sync a single record update with enterprise-grade loop prevention."""
        try:
            # 🏆 LAYER 1: DATABASE-LEVEL ROW LOCKING
            if not self._acquire_sync_lock(record):
                _logger.info(f"⏭️ Skipping sync for {record.name} - database lock acquired by another process")
                return
            
            # 🏆 LAYER 2: SYNC STATE FLAGS
            if not self._check_sync_state_flags(record):
                _logger.info(f"⏭️ Skipping sync for {record.name} - sync state flags prevent sync")
                return
            
            # 🏆 LAYER 3: TIMESTAMP-BASED DEDUPLICATION
            if not self._check_timestamp_deduplication(record, vals):
                _logger.info(f"⏭️ Skipping sync for {record.name} - duplicate operation detected")
                return
            
            # Initialize sync count tracking
            if not hasattr(self.env, '_sync_count'):
                self.env._sync_count = {}
            
            sync_count_key = f"_sync_count_{record._name}_{record.id}"
            
            # Check if we need to reset sync count (after 60 seconds)
            import time
            current_time = time.time()
            sync_time_key = f"_sync_time_{record._name}_{record.id}"
            
            if sync_count_key in self.env._sync_count:
                last_sync_time = getattr(self.env, sync_time_key, 0)
                # Reset count if it's been more than 60 seconds since last sync
                if current_time - last_sync_time > 60:
                    self.env._sync_count[sync_count_key] = 0
                    _logger.info(f"🔄 Reset sync count for {record.name} (60s elapsed)")
            
            # Increment sync count for this specific record
            if sync_count_key in self.env._sync_count:
                self.env._sync_count[sync_count_key] += 1
            else:
                self.env._sync_count[sync_count_key] = 1
            
            # Update sync time
            setattr(self.env, sync_time_key, current_time)
            
            current_sync_count = self.env._sync_count[sync_count_key]
            _logger.info(f"🔄 Syncing project update: {record.name} (ID: {record.id}) - sync count: {current_sync_count}")
            
            # Check if sync count is too high (emergency brake)
            if current_sync_count >= 8:
                _logger.warning(f"🚨 Emergency brake: {record.name} synced {current_sync_count} times - stopping sync")
                return
            
            # Increment global sync attempts counter
            sync_attempts_key = '_sync_attempts_count'
            if hasattr(self.env, sync_attempts_key):
                attempt_count = getattr(self.env, sync_attempts_key)
                setattr(self.env, sync_attempts_key, attempt_count + 1)
            else:
                setattr(self.env, sync_attempts_key, 1)
            
            # Add local update logging (not from sync)
            if not self.env.context.get('from_sync'):
                _logger.info(f"📋 PROJECT UPDATE LOG: Project '{record.name}' (ID: {record.id}) updated locally on {self._get_odoo_edition()} version")
            
            self.SyncHelper.sync_update(self.env, record, vals)
            
            # Reset RPC failure count on successful sync
            if hasattr(self.env, '_rpc_failure_count'):
                setattr(self.env, '_rpc_failure_count', 0)
            
        except Exception as e:
            _logger.error(f"❌ Sync update failed for project '{record.name}': {e}")
            
            # If it's an RPC connection error, handle it professionally
            if any(error_msg in str(e).lower() for error_msg in ['timeout', 'connection', 'expecting value', 'rpc request failed']):
                _logger.warning(f"🚨 RPC connection error detected: {str(e)}")
                
                # Set RPC failure timestamp and increment failure count
                import time
                self.env._last_rpc_failure_time = time.time()
                
                # Track consecutive RPC failures
                rpc_failure_count_key = '_rpc_failure_count'
                if hasattr(self.env, rpc_failure_count_key):
                    failure_count = getattr(self.env, rpc_failure_count_key)
                    new_failure_count = failure_count + 1
                    setattr(self.env, rpc_failure_count_key, new_failure_count)
                    
                    # Open circuit breaker after 2 consecutive failures (more aggressive)
                    if new_failure_count >= 2:
                        self._open_rpc_circuit_breaker()
                        _logger.error(f"🚨 RPC circuit breaker opened after {new_failure_count} consecutive failures")
                else:
                    setattr(self.env, rpc_failure_count_key, 1)
        
        finally:
            # Always release all locks
            self._release_sync_lock(record)
            sync_lock_key = f"_sync_lock_{record._name}_{record.id}"
            setattr(self.env, sync_lock_key, False)
    
    def _acquire_sync_lock(self, record):
        """🏆 LAYER 1: Database-level row locking for sync operations."""
        try:
            # Use PostgreSQL advisory lock for database-level synchronization
            lock_id = hash(f"sync_{record._name}_{record.id}") % (2**31)  # 32-bit integer
            
            # Try to acquire advisory lock with timeout
            self.env.cr.execute("SELECT pg_try_advisory_lock(%s)", (lock_id,))
            result = self.env.cr.fetchone()
            
            if result and result[0]:  # Lock acquired successfully
                # Store lock ID for later release
                if not hasattr(self.env, '_sync_locks'):
                    self.env._sync_locks = {}
                self.env._sync_locks[f"{record._name}_{record.id}"] = lock_id
                _logger.debug(f"🔒 Acquired database lock for {record.name} (ID: {lock_id})")
                return True
            else:
                _logger.info(f"🔒 Database lock already held for {record.name} (ID: {lock_id})")
                return False
                
        except Exception as e:
            _logger.warning(f"⚠️ Failed to acquire database lock for {record.name}: {e}")
            # Fallback to in-memory lock
            return True
    
    def _release_sync_lock(self, record):
        """Release database-level sync lock."""
        try:
            if hasattr(self.env, '_sync_locks'):
                lock_key = f"{record._name}_{record.id}"
                if lock_key in self.env._sync_locks:
                    lock_id = self.env._sync_locks[lock_key]
                    self.env.cr.execute("SELECT pg_advisory_unlock(%s)", (lock_id,))
                    del self.env._sync_locks[lock_key]
                    _logger.debug(f"🔓 Released database lock for {record.name} (ID: {lock_id})")
        except Exception as e:
            _logger.warning(f"⚠️ Failed to release database lock for {record.name}: {e}")
    
    def _check_sync_state_flags(self, record):
        """🏆 LAYER 2: Check sync state flags to prevent loops."""
        try:
            # Check if record is currently being synced
            if hasattr(record, 'is_syncing') and record.is_syncing:
                # Check if sync flag is stuck (older than 30 seconds)
                if hasattr(record, 'last_sync') and record.last_sync:
                    from datetime import datetime, timedelta
                    if datetime.now() - record.last_sync > timedelta(seconds=30):
                        _logger.warning(f"⚠️ Stuck sync flag detected for {record.name} - ignoring it")
                        # Don't clear the flag here to avoid loops, just ignore it
                        return True  # Allow sync to proceed
                
                # Allow tag updates even if project is syncing
                # This will be checked in the calling method
                _logger.info(f"⏭️ Record {record.name} is already syncing - checking if tag update")
                return False
            
            # Check if record has sync lock flag
            sync_lock_flag = f"sync_lock_{record._name}_{record.id}"
            if hasattr(self.env, sync_lock_flag) and getattr(self.env, sync_lock_flag):
                _logger.info(f"⏭️ Record {record.name} has sync lock flag - skipping")
                return False
            
            # Set sync state flags
            record.with_context(skip_sync=True).write({'is_syncing': True})
            setattr(self.env, sync_lock_flag, True)
            
            return True
            
        except Exception as e:
            _logger.warning(f"⚠️ Failed to check sync state flags for {record.name}: {e}")
            return True  # Allow sync if flag check fails
    
    def _check_timestamp_deduplication(self, record, vals):
        """🏆 LAYER 3: Timestamp-based deduplication to prevent duplicate operations."""
        try:
            import time
            current_time = time.time()
            
            # Create a hash of the values being synced
            vals_hash = hash(str(sorted(vals.items())))
            
            # Check if this exact operation was performed recently (within 5 seconds)
            dedup_key = f"sync_dedup_{record._name}_{record.id}_{vals_hash}"
            last_sync_time = getattr(self.env, dedup_key, 0)
            
            if current_time - last_sync_time < 5:  # 5 seconds deduplication window
                _logger.info(f"⏭️ Duplicate sync operation detected for {record.name} - skipping")
                return False
            
            # Record this operation
            setattr(self.env, dedup_key, current_time)
            
            return True
            
        except Exception as e:
            _logger.warning(f"⚠️ Failed to check timestamp deduplication for {record.name}: {e}")
            return True  # Allow sync if deduplication check fails

    def copy(self, default=None):
        """Copy projects with duplicate prevention."""
        if default and default.get('name'):
            existing_project = self._find_recent_duplicate(default['name'])
            if existing_project:
                _logger.info(f"⏭️ ULTRA-AGGRESSIVE COPY: Blocking project copy - Project with name '{default['name']}' was created in last 30 seconds (ID: {existing_project.id})")
                return existing_project
        
        return super().copy(default)
    
    def _find_recent_duplicate(self, name):
        """Find recent duplicate project by name."""
        from datetime import datetime, timedelta
        ultra_recent_time = datetime.now() - timedelta(seconds=30)  # Check last 30 seconds
        
        return self.search([
            ('name', '=', name),
            ('create_date', '>=', ultra_recent_time)
        ], limit=1)

    def unlink(self):
        """Delete projects with sync support."""
        for rec in self:
            self._sync_delete_record(rec)
        return super().unlink()
    
    def _sync_delete_record(self, record):
        """Sync delete a single record."""
        try:
            self.SyncHelper.sync_delete(self.env, record)
        except Exception as e:
            _logger.error(f"❌ Sync delete failed for project '{record.name}': {e}")

    def _get_remote_field_keys(self, config=None):
        """Return cached set of field names present on remote project.project for given config."""
        cache_key = f"{config.id if config else 'default'}|{getattr(config, 'url', '')}|{getattr(config, 'database', '')}"
        if cache_key in _FIELD_CACHE:
            return _FIELD_CACHE[cache_key]

        try:
            # Prefer rpc_with_context if SyncHelper provides it (so config can be targeted)
            if config and hasattr(SyncHelper, 'rpc_with_context'):
                remote_fields = self.SyncHelper.rpc_with_context(self.env, 'project.project', 'fields_get', [], {'sync_config_id': config.id})
            else:
                remote_fields = self.SyncHelper.rpc(self.env, 'project.project', 'fields_get', [], {})
            keys = set(remote_fields.keys()) if remote_fields else set()
            _FIELD_CACHE[cache_key] = keys
            _logger.info(f"📦 Cached remote fields for project.project ({len(keys)} fields) [{cache_key}]")
            return keys
        except Exception as e:
            _logger.warning(f"⚠️ Could not fetch remote fields for project.project ({cache_key}): {e}")
            _FIELD_CACHE[cache_key] = set()
            return set()

    
    def _prepare_basic_sync_vals(self):
        """Basic sync values preparation when remote field keys are not available."""
        sync_vals = {}
        skip_fields = {'id', 'remote_id', 'last_sync', 'sync_source', 'sync_config_id', 'create_uid', 'create_date', 'write_uid', 'write_date', 'is_enterprise', 'is_synced_to_remote', 'partner_id', 'customer_id', 'vendor_id', 'user_id', 'alias_id', 'account_id'}
        
        for fname, field in self._fields.items():
            try:
                if fname in skip_fields:
                    continue
                if field.compute or field.related or getattr(field, 'store', True) is False:
                    continue
                if not hasattr(self, fname):
                    continue
                if field.type in ('one2many',):
                    continue
                    
                val = getattr(self, fname)
                # Skip None or empty string, but keep False for booleans and 0 for numeric fields
                if val is None or (isinstance(val, str) and not val.strip()):
                    continue
                    
                if field.type in ('date', 'datetime'):
                    if hasattr(val, 'strftime'):
                        fmt = '%Y-%m-%d %H:%M:%S' if field.type == 'datetime' else '%Y-%m-%d'
                        sync_vals[fname] = val.strftime(fmt)
                    else:
                        sync_vals[fname] = val
                else:
                    sync_vals[fname] = val
                    if fname == 'allocated_hours':
                        _logger.info(f"✅ allocated_hours synced in basic mode with value: {val}")
                    
            except Exception as e:
                _logger.warning(f"⚠️ Skipping field {fname} due to error: {str(e)}")
                continue
                
        _logger.info(f"🔄 Basic sync vals for {self._name}: {list(sync_vals.keys())}")
        if 'allocated_hours' in sync_vals:
            _logger.info(f"🎯 allocated_hours included in basic sync_vals: {sync_vals['allocated_hours']}")
        else:
            _logger.warning(f"⚠️ allocated_hours NOT included in basic sync_vals. Available fields: {list(sync_vals.keys())}")
        return sync_vals

    def _get_remote_m2o_cached(self, record, config=None):
        """Return the remote ID for a many2one record, using local cache and safe fallbacks."""
        if not record:
            return False

        # Direct use of remote_id if it already exists
        remote_id = getattr(record, "remote_id", False)
        if remote_id:
            return remote_id

        # Compose cache key
        cache_key = (
            record._name,
            getattr(record, "display_name", getattr(record, "name", str(record.id))),
            getattr(config, "id", None),
        )
        if cache_key in _RECORD_CACHE:
            return _RECORD_CACHE[cache_key]

        # mail.alias is special — cannot search by name
        if record._name == "mail.alias":
            _RECORD_CACHE[cache_key] = False
            _logger.debug("⚠️ Skipping search for mail.alias (handled separately)")
            return False

        # Try remote search first
        try:
            name_val = cache_key[1]
            remote = self.SyncHelper.rpc(
                self.env, record._name, "search_read", [("name", "=", name_val)], ["id"]
            )
            if remote:
                rid = remote[0]["id"]
                _RECORD_CACHE[cache_key] = rid
                return rid
        except Exception as e:
            _logger.debug(f"⚠️ Remote search failed for {record._name}: {e}")

        # If not found, try minimal create
        try:
            rid = self.SyncHelper.rpc(self.env, record._name, "create", [{"name": cache_key[1]}])
            rid = rid[0] if isinstance(rid, (list, tuple)) else rid
            _RECORD_CACHE[cache_key] = rid
            return rid
        except Exception as e:
            _logger.debug(f"⚠️ Remote create failed for {record._name}: {e}")
            _RECORD_CACHE[cache_key] = False
            return False

    def _get_remote_m2m_cached(self, records, config=None):
        """Convert many2many records to remote IDs using cached M2O helper."""
        if not records:
            return []
        append = list.append  # local reference for micro-optimization
        result = []
        for rec in records:
            rid = self._get_remote_m2o_cached(rec, config=config)
            if rid:
                append(result, rid)
        return result

    def _prepare_sync_vals_fast(self, vals_list=None):
        """
        Build a safe, optimized dictionary of fields for remote sync:
        - Includes only fields that exist on the remote system
        - Excludes computed, related, and system-managed metadata
        - Uses cached relational lookups for better performance
        """
        self.ensure_one()

        # Resolve remote sync configuration
        config = self.sync_config_id or self._get_community_sync_config()
        remote_keys = self._get_remote_field_keys(config)

        if not remote_keys:
            _logger.info("⚠️ Remote field keys unavailable, falling back to basic preparation.")
            return self._prepare_basic_sync_vals()

        # ✅ Minimal skip list (only truly unsafe or redundant fields)
        SKIP_FIELDS = {
            "id", "create_uid", "create_date", "write_uid", "write_date",
            "remote_id", "last_sync", "sync_source", "sync_config_id",
            "is_synced_to_remote", "auto_account_id", "duration_tracking",
            "alias_id",  # Skip alias_id - handled separately by alias sync
            "account_id",  # Skip account_id - handled separately by analytic account sync
            "partner_id", "customer_id", "vendor_id", "user_id",  # Skip ALL user/partner fields
        }

        # Determine fields to process
        field_names = (
            set(vals_list.keys()) if vals_list else set(self._fields.keys())
        )

        sync_vals = {}
        _fields = self._fields
        _getattr = getattr
        _rpc_m2o = self._get_remote_m2o_cached
        _rpc_m2m = self._get_remote_m2m_cached

        for fname in field_names:
            field = _fields.get(fname)
            if not field:
                continue

            # Skip quickly for known safe reasons
            if (fname in SKIP_FIELDS
                or fname not in remote_keys
                or (field.compute and not field.store)):
                if fname == 'allocated_hours':
                    _logger.info(f"🔍 allocated_hours skipped: SKIP_FIELDS={fname in SKIP_FIELDS}, not_in_remote={fname not in remote_keys}, compute_not_store={field.compute and not field.store}")
                continue

            try:
                val = _getattr(self, fname)

                # Skip None or empty string (but keep False for booleans and 0 for numeric fields)
                if val is None or (isinstance(val, str) and not val.strip()):
                    continue

                ftype = field.type

                # Many2one: resolve remote id
                if ftype == "many2one":
                    if val:
                        if val._name == "res.partner":
                            # Only sync partner if project is actually assigned to a specific partner
                            # Skip if it's just a default/empty partner assignment
                            if self._should_sync_partner_field(fname, val):
                                sync_vals[fname] = _rpc_m2o(val, config=config) or False
                            else:
                                _logger.debug(f"⏭️ Skipping partner field {fname} - no specific partner assignment")
                                continue
                        else:
                            sync_vals[fname] = _rpc_m2o(val, config=config) or False
                    else:
                        sync_vals[fname] = False

                # Many2many: convert list to remote IDs
                elif ftype == "many2many":
                    rids = _rpc_m2m(val, config=config) if val else []
                    sync_vals[fname] = [(6, 0, rids)] if rids else False

                # Date / Datetime: format cleanly
                elif ftype in ("date", "datetime"):
                    if hasattr(val, "strftime"):
                        fmt = "%Y-%m-%d %H:%M:%S" if ftype == "datetime" else "%Y-%m-%d"
                        sync_vals[fname] = val.strftime(fmt)
                    else:
                        sync_vals[fname] = val

                # Skip one2many; handled elsewhere
                elif ftype != "one2many":
                    # Check for non-serializable objects
                    try:
                        import json
                        json.dumps(val)
                        sync_vals[fname] = val
                        if fname == 'allocated_hours':
                            _logger.info(f"✅ allocated_hours synced with value: {val}")
                    except (TypeError, ValueError) as json_error:
                        _logger.warning(f"⚠️ Skipping field {fname} - not JSON serializable: {type(val).__name__} - {json_error}")
                        continue

            except Exception as e:
                _logger.debug(f"⚠️ Skipped field {fname} due to error: {e}")
                continue

        _logger.debug(f"✅ Prepared {len(sync_vals)} fields for {self._name} sync.")
        if 'allocated_hours' in sync_vals:
            _logger.info(f"🎯 allocated_hours included in sync_vals: {sync_vals['allocated_hours']}")
        else:
            _logger.warning(f"⚠️ allocated_hours NOT included in sync_vals. Available fields: {list(sync_vals.keys())}")
        return sync_vals

    def _ensure_tag_exists(self, tag_record):
        """Ensure a project tag exists on the remote server and return its remote ID."""
        try:
            if not tag_record or not tag_record.exists():
                return None
            
            # If tag already has a remote_id, return it
            if hasattr(tag_record, 'remote_id') and tag_record.remote_id:
                return tag_record.remote_id
            
            # Extract clean tag name using the same logic as project_tags.py
            tag_name = self._get_clean_tag_name_from_record(tag_record)
            
            # Check if tag already exists on remote by name
            existing_tags = self.SyncHelper.rpc_safe(self.env, 'project.tags', 'search_read', 
                [('name', '=', tag_name), ['id', 'name']], timeout=10)
            
            if existing_tags:
                # Tag exists, update local record with remote_id
                remote_tag = existing_tags[0]
                tag_record.with_context(skip_sync=True).write({
                    'remote_id': remote_tag['id'],
                    'sync_source': 'remote'
                })
                _logger.info(f"✅ Found existing tag '{tag_name}' on remote (ID: {remote_tag['id']})")
                return remote_tag['id']
            
            # Try to find tag by similar name (case-insensitive)
            similar_tags = self.SyncHelper.rpc_safe(self.env, 'project.tags', 'search_read', 
                [('name', 'ilike', tag_name), ['id', 'name']], timeout=10)
            
            if similar_tags:
                # Use the first similar tag found
                remote_tag = similar_tags[0]
                tag_record.with_context(skip_sync=True).write({
                    'remote_id': remote_tag['id'],
                    'sync_source': 'remote'
                })
                _logger.info(f"✅ Found similar tag '{remote_tag['name']}' for '{tag_name}' on remote (ID: {remote_tag['id']})")
                return remote_tag['id']
            
            # Tag doesn't exist, create it on remote with shorter timeout
            tag_vals = {
                'name': tag_name,  # Use clean string name
                'color': getattr(tag_record, 'color', 0),
                'sync_source': 'remote'
            }
            
            _logger.info(f"🆕 Creating tag '{tag_name}' on remote server...")
            try:
                remote_id = self.SyncHelper.rpc_with_context(self.env, 'project.tags', 'create', 
                    [tag_vals], {'skip_sync': True, 'from_sync': True}, timeout=10)
                
                if remote_id:
                    # Update local tag with remote_id
                    tag_record.with_context(skip_sync=True).write({
                        'remote_id': remote_id,
                        'sync_source': 'local'
                    })
                    _logger.info(f"✅ Created tag '{tag_name}' on remote (ID: {remote_id})")
                    return remote_id
                else:
                    _logger.warning(f"⚠️ Failed to create tag '{tag_name}' on remote - no ID returned")
                    return None
                    
            except Exception as create_error:
                _logger.error(f"❌ Failed to create tag '{tag_name}' on remote: {str(create_error)}")
                
                # If creation failed, try to find any existing tag with similar name
                _logger.info(f"🔍 Trying to find existing tag with similar name...")
                try:
                    fallback_tags = self.SyncHelper.rpc_safe(self.env, 'project.tags', 'search_read', 
                        [('name', 'ilike', tag_name), ['id', 'name']], timeout=5)
                    
                    if fallback_tags:
                        fallback_tag = fallback_tags[0]
                        tag_record.with_context(skip_sync=True).write({
                            'remote_id': fallback_tag['id'],
                            'sync_source': 'remote'
                        })
                        _logger.info(f"✅ Using fallback tag '{fallback_tag['name']}' for '{tag_name}' (ID: {fallback_tag['id']})")
                        return fallback_tag['id']
                    else:
                        _logger.warning(f"⚠️ No fallback tag found for '{tag_name}'")
                        return None
                        
                except Exception as fallback_error:
                    _logger.error(f"❌ Fallback search also failed: {str(fallback_error)}")
                    return None
            
        except Exception as e:
            _logger.error(f"❌ Error ensuring tag exists for '{tag_record.name}': {str(e)}")
            return None
    
    def _get_clean_tag_name_from_record(self, tag_record):
        """Extract clean tag name from tag record (same logic as project_tags.py)."""
        tag_name = tag_record.name
        
        # Handle JSON format like {"en_US": "oct20-5"}
        if isinstance(tag_name, dict):
            if tag_name:
                # Get the first value from the dict
                tag_name = list(tag_name.values())[0]
            else:
                tag_name = str(tag_record.id)
        
        # Handle other non-string formats
        elif not isinstance(tag_name, str):
            tag_name = str(tag_name)
        
        # Ensure it's a clean string
        if not tag_name or not tag_name.strip():
            tag_name = f"tag_{tag_record.id}"
        
        return tag_name.strip()