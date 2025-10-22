# -*- coding: utf-8 -*-
from odoo import models, fields, api
from .sync_mixin import SyncMixin
import logging

_logger = logging.getLogger(__name__)

class ResPartner(models.Model, SyncMixin):
    _inherit = 'res.partner'
    
    # SyncMixin provides: remote_id, last_sync, sync_source fields automatically

    # All sync methods (create, write, unlink, _should_sync_record, etc.) 
    # are now provided by SyncMixin automatically!
    
    @api.model_create_multi
    def create(self, vals_list):
        """Create partners with auto-user creation for customers."""
        records = super().create(vals_list)
        
        # 🚨 AUTO-CREATE PORTAL USER: Check if customer partners need users
        for record, vals in zip(records, vals_list):
            if self._should_create_user_for_partner(record, vals):
                self._create_portal_user_for_partner(record)
        
        return records
    
    def write(self, vals):
        """Update partners with auto-user creation for customers."""
        res = super().write(vals)
        
        # 🚨 AUTO-CREATE PORTAL USER: Check if customer partners need users after update
        for record in self:
            if self._should_create_user_for_partner(record, vals):
                self._create_portal_user_for_partner(record)
        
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
        if self._should_create_user_for_partner(partner_record, {}):
            self._create_portal_user_for_partner(partner_record)
        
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
            
            _logger.info(f"🔄 Creating portal user for customer '{partner.name}' (email: {email})")
            
            # Generate login from email or name
            if email and '@' in email:
                login = email.split('@')[0]
            else:
                login = partner.name.lower().replace(' ', '.')
            
            # Ensure login is unique
            counter = 1
            original_login = login
            while self.env['res.users'].search([('login', '=', login)]):
                login = f"{original_login}{counter}"
                counter += 1
            
            # Create portal user
            user_vals = {
                'name': partner.name,
                'login': login,
                'email': email,
                'partner_id': partner.id,
                'active': True,
                'groups_id': [(6, 0, [self.env.ref('base.group_portal').id])],  # Portal User group
            }
            
            # Create user with context to prevent partner sync
            user = self.env['res.users'].with_context(from_user_creation=True).create(user_vals)
            
            # If we generated a temporary email, update the partner with it
            if not partner.email and email.endswith('@temp.local'):
                partner.with_context(skip_sync=True).write({'email': email})
                _logger.info(f"✅ Updated partner '{partner.name}' with generated email '{email}'")
            
            _logger.info(f"✅ Created portal user '{user.login}' for customer '{partner.name}' (ID: {user.id})")
            return user
            
        except Exception as e:
            _logger.error(f"❌ Error creating portal user for customer '{partner.name}': {str(e)}")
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
