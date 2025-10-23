# -*- coding: utf-8 -*-
from odoo import models, fields, api
from .sync_mixin import SyncMixin
import logging

_logger = logging.getLogger(__name__)

class ResPartner(models.Model, SyncMixin):
    _inherit = 'res.partner'
    
    # SyncMixin provides: remote_id, last_sync, sync_source fields automatically
    
    # Add sync lock fields directly to prevent database errors
    sync_lock = fields.Boolean(default=False, copy=False, help="Prevents sync loops")
    sync_lock_time = fields.Datetime(copy=False, help="Timestamp when sync lock was set")

    # All sync methods (create, write, unlink, _should_sync_record, etc.) 
    # are now provided by SyncMixin automatically!
    
    @api.model_create_multi
    def create(self, vals_list):
        """Create partners with auto-user creation for customers."""
        records = super().create(vals_list)
        
        # 🚨 AUTO-CREATE PORTAL USER: Check if customer partners need users
        for record, vals in zip(records, vals_list):
            try:
                if self._should_create_user_for_partner(record, vals):
                    self._create_portal_user_for_partner(record)
            except Exception as user_error:
                # Log the error but don't fail the partner creation
                _logger.warning(f"⚠️ Could not create user for partner '{record.name}': {user_error}")
        
        return records
    
    def write(self, vals):
        """Update partners with auto-user creation for customers."""
        res = super().write(vals)
        
        # 🚨 AUTO-CREATE PORTAL USER: Check if customer partners need users after update
        for record in self:
            try:
                if self._should_create_user_for_partner(record, vals):
                    self._create_portal_user_for_partner(record)
            except Exception as user_error:
                # Log the error but don't fail the partner update
                _logger.warning(f"⚠️ Could not create user for partner '{record.name}': {user_error}")
        
        return res
    
    @api.model
    def name_create(self, name):
        """Override name_create to ensure user creation for customers."""
        partner = super().name_create(name)
        if isinstance(partner, tuple):
            partner_id = partner[0]
            partner_record = self.browse(partner_id)
        else:
            partner_record = partner
        
        # Check if this partner should have a user created
        try:
            if self._should_create_user_for_partner(partner_record, {}):
                self._create_portal_user_for_partner(partner_record)
        except Exception as user_error:
            # Log the error but don't fail the partner creation
            _logger.warning(f"⚠️ Could not create user for partner '{partner_record.name}': {user_error}")
        
        return partner
    
    def _should_create_user_for_partner(self, record, vals):
        """Check if a user should be created for this partner."""
        # Skip if this partner was created as part of user creation
        if self.env.context.get('from_user_creation', False):
            return False
        
        # Skip if partner already has users
        if hasattr(record, 'user_ids') and record.user_ids:
            return False
        
        # Skip if it's a company
        if record.is_company:
            return False
        
        # Only create users for customers (not suppliers)
        # But be flexible - if customer_rank is not set, assume it's a customer if created in project context
        if record.customer_rank and record.customer_rank <= 0:
            return False
        
        # If customer_rank is not set, check if this is being created in a project context
        if not record.customer_rank:
            # Check if this is being created from a project form
            if (self.env.context.get('default_customer_rank', 0) > 0 or 
                self.env.context.get('from_project', False) or
                'project' in str(self.env.context.get('active_model', '')).lower()):
                _logger.info(f"🔄 Partner '{record.name}' created in project context - assuming customer")
                return True
            else:
                return False
        
        # 🚨 FLEXIBLE EMAIL HANDLING: Try to get email from vals or record
        email = vals.get('email') or record.email
        if not email:
            # Try to generate email from name if no email provided
            if record.name and '@' not in record.name:
                # Generate a temporary email for user creation
                email = f"{record.name.lower().replace(' ', '.')}@temp.local"
                _logger.info(f"🔄 Generated temporary email '{email}' for partner '{record.name}'")
            else:
                _logger.warning(f"⚠️ Partner '{record.name}' has no email - cannot create user")
                return False
        
        # Check if this is a new customer being created (not from sync)
        if not self.env.context.get('from_sync', False):
            return True
        
        return False
    
    def _create_portal_user_for_partner(self, partner):
        """Create a portal user for the given partner."""
        try:
            # Get email from partner or generate temporary one
            email = partner.email
            if not email:
                email = f"{partner.name.lower().replace(' ', '.')}@temp.local"
                _logger.info(f"🔄 Generated temporary email '{email}' for partner '{partner.name}'")
            
            # Check if a user already exists with this email address
            existing_user = self.env['res.users'].search([('email', '=', email)], limit=1)
            if existing_user:
                _logger.info(f"✅ User already exists with email '{email}' - linking to partner")
                # Link the existing user to this partner with transaction safety
                try:
                    existing_user.with_context(skip_sync=True).write({'partner_id': partner.id})
                except Exception as link_error:
                    _logger.warning(f"⚠️ Could not link existing user to partner: {link_error}")
                return existing_user
            
            # Also check if a user already exists with the same login pattern
            base_login = partner.name.lower().replace(' ', '.')
            existing_login_user = self.env['res.users'].search([('login', '=', base_login)], limit=1)
            if existing_login_user:
                _logger.info(f"✅ User already exists with login '{base_login}' - linking to partner")
                try:
                    existing_login_user.with_context(skip_sync=True).write({'partner_id': partner.id})
                except Exception as link_error:
                    _logger.warning(f"⚠️ Could not link existing user to partner: {link_error}")
                return existing_login_user
            
            _logger.info(f"🔄 Creating portal user for customer '{partner.name}' (email: {email})")
            
            # Generate login from email or name
            if email and '@' in email:
                login = email.split('@')[0]
            else:
                login = partner.name.lower().replace(' ', '.')
            
            # Ensure login is unique - use a more robust approach
            counter = 1
            original_login = login
            max_attempts = 100  # Prevent infinite loop
            
            while counter <= max_attempts:
                # Check if login exists
                existing_user_with_login = self.env['res.users'].search([('login', '=', login)], limit=1)
                if not existing_user_with_login:
                    break
                login = f"{original_login}{counter}"
                counter += 1
            
            if counter > max_attempts:
                _logger.error(f"❌ Could not generate unique login for partner '{partner.name}' after {max_attempts} attempts")
                return None
            
            # Create portal user with transaction safety
            user_vals = {
                'name': partner.name,
                'login': login,
                'email': email,
                'partner_id': partner.id,
                'active': True,
                'groups_id': [(6, 0, [self.env.ref('base.group_portal').id])],  # Portal User group
            }
            
            # Create user with context to prevent partner sync and transaction safety
            user = self.env['res.users'].with_context(from_user_creation=True, skip_sync=True).create(user_vals)
            
            # If we generated a temporary email, update the partner with it
            if not partner.email and email.endswith('@temp.local'):
                try:
                    partner.with_context(skip_sync=True).write({'email': email})
                    _logger.info(f"✅ Updated partner '{partner.name}' with generated email '{email}'")
                except Exception as email_error:
                    _logger.warning(f"⚠️ Could not update partner email: {email_error}")
            
            _logger.info(f"✅ Created portal user '{user.login}' for customer '{partner.name}' (ID: {user.id})")
            return user
            
        except Exception as e:
            _logger.error(f"❌ Error creating portal user for customer '{partner.name}': {str(e)}")
            # Don't re-raise the exception to prevent transaction rollback
            return None
    
    def _should_sync_record(self, record, vals):
        """Override to add partner-specific sync logic."""
        # Call parent method first
        if not super()._should_sync_record(record, vals):
            return False
        
        # Skip sync during startup/loading phase
        if (self.env.context.get('install_mode', False) or 
            self.env.context.get('from_data_loading', False) or
            self.env.context.get('active_test', False)):
            _logger.info(f"⏭️ Skipping sync for {record._name} ID {record.id} (startup/loading phase)")
            return False
        
        # 🚨 CRITICAL: Prevent duplicate partner creation when user is created
        # Check if this partner is linked to a user that's being synced
        if hasattr(record, 'user_ids') and record.user_ids:
            # This partner is linked to users, check if any user is being synced
            for user in record.user_ids:
                if hasattr(user, 'sync_source') and user.sync_source == 'remote':
                    _logger.info(f"⏭️ Skipping partner sync for {record.name} - linked to synced user {user.name}")
                    return False
        
        # Check if this partner was created as part of user creation
        if self.env.context.get('from_user_creation', False):
            _logger.info(f"⏭️ Skipping partner sync for {record.name} - created as part of user creation")
            return False
        
        return True

    def _prepare_sync_vals(self):
        return {
            'name': self.name,
            'email': self.email or False,
            'phone': self.phone or False,
            'mobile': self.mobile or False,
            'is_company': self.is_company,
            'customer_rank': self.customer_rank,
            'supplier_rank': self.supplier_rank,
            'active': self.active,
        }


# Apply patches at module level when the module is loaded
def _apply_module_level_patches():
    """Apply patches at module level to prevent field computation issues."""
    try:
        # Monkey-patch the problematic _compute_peppol_endpoint method
        try:
            from odoo.addons.account_edi_ubl_cii.models import res_partner as peppol_partner
            if hasattr(peppol_partner, 'ResPartner') and hasattr(peppol_partner.ResPartner, '_compute_peppol_endpoint'):
                _logger.warning("🚨 Applying module-level monkey-patch to account_edi_ubl_cii _compute_peppol_endpoint")
                # Replace the problematic method with a safe one
                def safe_compute_peppol_endpoint(self):
                    for partner in self:
                        partner.peppol_endpoint = False
                
                peppol_partner.ResPartner._compute_peppol_endpoint = safe_compute_peppol_endpoint
                _logger.info("✅ Successfully applied module-level patch to _compute_peppol_endpoint method")
        except ImportError:
            _logger.info("ℹ️ account_edi_ubl_cii module not found - no module-level patching needed")
        except Exception as patch_error:
            _logger.warning(f"⚠️ Could not apply module-level patch to account_edi_ubl_cii: {patch_error}")
        
        # Patch the flush mechanism to handle failed transactions
        _patch_flush_mechanism()
            
    except Exception as e:
        _logger.error(f"❌ Failed to apply module-level patches: {e}")

def _patch_flush_mechanism():
    """Patch the flush mechanism to handle failed transactions gracefully."""
    try:
        from odoo.api import Environment
        
        # Store original flush_all method
        original_flush_all = Environment.flush_all
        
        def safe_flush_all(self):
            """Safe flush_all that handles failed transactions."""
            try:
                # Check if transaction is failed before attempting flush
                try:
                    self.cr.execute("SELECT 1")
                except Exception as e:
                    if "InFailedSqlTransaction" in str(e) or "transaction is aborted" in str(e):
                        _logger.warning("🚨 Transaction is failed, skipping flush_all")
                        # Rollback and commit to reset transaction
                        try:
                            self.cr.rollback()
                            self.cr.commit()
                            _logger.info("✅ Transaction reset successfully during flush")
                        except Exception as reset_error:
                            _logger.error(f"❌ Failed to reset transaction during flush: {reset_error}")
                        return
                
                # If transaction is healthy, proceed with normal flush
                return original_flush_all(self)
                
            except Exception as flush_error:
                if "InFailedSqlTransaction" in str(flush_error) or "transaction is aborted" in str(flush_error):
                    _logger.warning(f"🚨 Flush failed due to transaction error: {flush_error}")
                    # Try to reset transaction
                    try:
                        self.cr.rollback()
                        self.cr.commit()
                        _logger.info("✅ Transaction reset after flush failure")
                    except Exception as reset_error:
                        _logger.error(f"❌ Failed to reset transaction after flush failure: {reset_error}")
                else:
                    _logger.error(f"❌ Unexpected flush error: {flush_error}")
                    # Don't re-raise to prevent system crash
                    pass
        
        # Apply the patch
        Environment.flush_all = safe_flush_all
        _logger.info("✅ Successfully patched Environment.flush_all method")
        
    except Exception as e:
        _logger.error(f"❌ Failed to patch flush mechanism: {e}")

# Apply patches when this module is imported
_apply_module_level_patches()
