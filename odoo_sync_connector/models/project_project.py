# *- coding: utf-8 -*-
from odoo import models, fields, api
from .sync_mixin import SyncMixin
import logging
import datetime

_logger = logging.getLogger(__name__)

# Simple in-memory caches (process-lifetime)
_FIELD_CACHE = {}
_RECORD_CACHE = {}

class ProjectProject(models.Model, SyncMixin):
    _inherit = 'project.project'
    
    # SyncMixin provides: remote_id, last_sync, sync_source fields automatically
    
    # All sync methods (create, write, unlink, _should_sync_record, etc.) 
    # are now provided by SyncMixin automatically!
    
    sync_config_id = fields.Many2one('sync.config', string='Sync Configuration', 
                                   help="Select which server configuration to sync this project to (Enterprise only)")
    is_enterprise = fields.Boolean(string='Is Enterprise', default=lambda self: self._get_odoo_edition() == "Enterprise",
                                 help="True if current Odoo instance is Enterprise edition")
    is_synced_to_remote = fields.Boolean(default=False, copy=False,
                                       help="Technical field to prevent duplicate sync operations")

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
        
        res = super().write(vals)
        
        for rec in self:
            if self._should_sync_update(rec, vals):
                self._sync_update_record(rec, vals)
        
        return res
    
    def _ensure_user_exists_for_partner(self, partner_id):
        """Ensure a user exists for the given partner ID."""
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
            
            # Ensure partner is marked as customer if not already
            if not partner.customer_rank or partner.customer_rank <= 0:
                partner.with_context(skip_sync=True).write({'customer_rank': 1})
                _logger.info(f"✅ Marked partner '{partner.name}' as customer")
            
            # Check if partner has required fields for user creation
            if not partner.email:
                # Generate temporary email for user creation
                email = f"{partner.name.lower().replace(' ', '.')}@temp.local"
                partner.with_context(skip_sync=True).write({'email': email})
                _logger.info(f"✅ Generated email '{email}' for partner '{partner.name}'")
            
            # Create user for the partner
            _logger.info(f"🔄 Creating user for partner '{partner.name}' (email: {partner.email})")
            
            # Generate login from email
            login = partner.email.split('@')[0]
            # Ensure login is unique
            counter = 1
            original_login = login
            while self.env['res.users'].search([('login', '=', login)]):
                login = f"{original_login}{counter}"
                counter += 1
            
            # Determine user type based on partner type
            if partner.customer_rank and partner.customer_rank > 0:
                # This is a customer - create portal user
                user_vals = {
                    'name': partner.name,
                    'login': login,
                    'email': partner.email,
                    'partner_id': partner.id,
                    'active': True,
                    'groups_id': [(6, 0, [self.env.ref('base.group_portal').id])],  # Portal User group
                }
                _logger.info(f"🔄 Creating portal user for customer '{partner.name}'")
            else:
                # This is not a customer - create internal user
                user_vals = {
                    'name': partner.name,
                    'login': login,
                    'email': partner.email,
                    'partner_id': partner.id,
                    'active': True,
                    'groups_id': [(6, 0, [self.env.ref('base.group_user').id])],  # Internal User group
                }
                
                # Add project user group if available
                try:
                    project_user_group = self.env.ref('project.group_project_user')
                    user_vals['groups_id'].append((4, project_user_group.id))
                except:
                    _logger.warning(f"⚠️ Project User group not found - user will be created without project permissions")
                _logger.info(f"🔄 Creating internal user for partner '{partner.name}'")
            
            # Create user with context to prevent partner sync
            user = self.env['res.users'].with_context(from_user_creation=True).create(user_vals)
            
            _logger.info(f"✅ Created user '{user.login}' for partner '{partner.name}' (ID: {user.id})")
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
        
        # Skip sync if project was recently synced
        if self._is_recently_synced(record):
            _logger.info(f"⏭️ Skipping sync for project {record.name} (recently synced within 5 seconds)")
            return False
        
        # Check emergency brake
        if self._is_emergency_brake_triggered(record):
            return False
        
        # Check if sync is disabled globally
        if self._is_sync_disabled_globally():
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
    
    def _is_recently_synced(self, record):
        """Check if project was recently synced."""
        if not record.last_sync:
            return False
        return (fields.Datetime.now() - record.last_sync).total_seconds() < 5
    
    def _is_emergency_brake_triggered(self, record):
        """Check if emergency brake is triggered for this record."""
        sync_count_key = f"_sync_count_{record._name}_{record.id}"
        
        if hasattr(self.env, sync_count_key):
            sync_count = getattr(self.env, sync_count_key)
            if sync_count >= 3:
                _logger.warning(f"🚨 Emergency brake: {record._name} {record.name} synced {sync_count} times - stopping")
                return True
            setattr(self.env, sync_count_key, sync_count + 1)
        else:
            setattr(self.env, sync_count_key, 1)
        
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
    
    def _sync_update_record(self, record, vals):
        """Sync a single record update."""
        try:
            # Initialize sync count tracking
            if not hasattr(self.env, '_sync_count'):
                self.env._sync_count = {}
            
            sync_count_key = f"_sync_count_{record._name}_{record.id}"
            _logger.info(f"🔄 Syncing project update: {record.name} (ID: {record.id}) - sync count: {self.env._sync_count.get(sync_count_key, 0)}")
            
            # Add local update logging (not from sync)
            if not self.env.context.get('from_sync'):
                _logger.info(f"📋 PROJECT UPDATE LOG: Project '{record.name}' (ID: {record.id}) updated locally on {self._get_odoo_edition()} version")
            
            self.SyncHelper.sync_update(self.env, record, vals)
            
        except Exception as e:
            _logger.error(f"❌ Sync update failed for project '{record.name}': {e}")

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
                if not val and val is not False:
                    continue
                    
                if field.type in ('date', 'datetime'):
                    if hasattr(val, 'strftime'):
                        fmt = '%Y-%m-%d %H:%M:%S' if field.type == 'datetime' else '%Y-%m-%d'
                        sync_vals[fname] = val.strftime(fmt)
                    else:
                        sync_vals[fname] = val
                else:
                    sync_vals[fname] = val
                    
            except Exception as e:
                _logger.warning(f"⚠️ Skipping field {fname} due to error: {str(e)}")
                continue
                
        _logger.info(f"🔄 Basic sync vals for {self._name}: {list(sync_vals.keys())}")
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
                continue

            try:
                val = _getattr(self, fname)

                # Skip None or empty string (but keep False for booleans)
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
                    sync_vals[fname] = val

            except Exception as e:
                _logger.debug(f"⚠️ Skipped field {fname} due to error: {e}")
                continue

        _logger.debug(f"✅ Prepared {len(sync_vals)} fields for {self._name} sync.")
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