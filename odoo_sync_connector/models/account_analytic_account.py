# -*- coding: utf-8 -*-
from odoo import models, fields, api
from .sync_helper import SyncHelper
import logging

_logger = logging.getLogger(__name__)

class AccountAnalyticAccount(models.Model):
    _inherit = 'account.analytic.account'

    remote_id = fields.Integer(copy=False)
    last_sync = fields.Datetime()
    sync_source = fields.Selection([
        ('local', 'Local'),
        ('remote', 'Remote')
    ], default='local', copy=False, help="Indicates if this record was created locally or synced from remote")


    @api.model_create_multi
    def create(self, vals_list):
        """
        Handles both single and multi-record creation.
        Skips sync for remote-created analytic accounts.
        """
        # Odoo may send multiple records at once
        for vals in vals_list:
            if self.env.context.get('skip_sync'):
                _logger.info(f"⏭️ Skipping sync for {self._name} (skip_sync context)")
                continue

            if vals.get('remote_id'):
                _logger.info(f"⏭️ Skipping sync for {self._name} (already has remote_id: {vals.get('remote_id')})")
                continue

        # Call the parent create
        records = super().create(vals_list)

        # Log a single message for batch creation
        _logger.info(f"ℹ️ Created {len(records)} analytic account(s); skipping direct sync (handled by project sync).")
        return records

    def write(self, vals):
        res = super().write(vals)
        
        # Only sync updates if the record has a remote_id (is linked)
        if self.remote_id and not self.env.context.get('skip_sync'):
            _logger.info(f"🔄 Syncing analytic account update for {self.name} (local ID: {self.id}, remote ID: {self.remote_id})")
            try:
                SyncHelper.sync_update(self.env, self, vals)
            except Exception as e:
                _logger.error(f"❌ Failed to sync analytic account update: {str(e)}")
        
        return res

    def unlink(self):
        # Skip sync for analytic accounts - they are handled by project sync
        return super().unlink()

    def _prepare_sync_vals(self):
        """Dynamic sync values - includes all fields and handles relational fields properly."""
        model_fields = self._fields
        sync_vals = {}
        
        for field_name, field in model_fields.items():
            # Skip internal fields
            if field_name in ['remote_id', 'last_sync', 'sync_source', 'id', 'create_date', 'write_date', 'create_uid', 'write_uid']:
                continue
                
            # Skip computed and related fields
            if field.compute or field.related:
                continue
                
            # Skip one2many fields (handled separately)
            if field.type == 'one2many':
                continue
                
            # Skip if field doesn't exist on this record
            if not hasattr(self, field_name):
                continue
                
            # Skip problematic fields that might not exist on remote server or cause FK violations
            if field_name in ['message_ids', 'activity_ids', 'message_follower_ids', 
                             'message_channel_ids', 'message_partner_ids', 'activity_summary', 
                             'activity_type_id', 'activity_date_deadline', 'activity_user_id', 
                             'activity_note', 'activity_state', 'message_needaction', 'message_has_error',
                             'message_attachment_count', 'message_main_attachment_id', 'message_is_follower',
                             'message_follower_count', 'message_partner_count', 'message_channel_count',
                             'message_unread', 'message_unread_counter', 'message_needaction_counter',
                             'message_has_error_counter', 'message_attachment_count', 'message_main_attachment_id',
                             'message_is_follower', 'message_follower_count', 'message_partner_count',
                             'message_channel_count', 'message_unread', 'message_unread_counter',
                             'message_needaction_counter', 'message_has_error_counter']:
                continue
                
            try:
                value = getattr(self, field_name)
                
                # Handle Many2one fields
                if field.type == 'many2one':
                    if value:
                        if field_name == 'company_id':
                            # Company ID should be the same on both sides
                            sync_vals[field_name] = value.id
                        elif field_name == 'plan_id':
                            # For plan_id, we'll let Odoo handle it automatically
                            # or we can try to find a matching plan
                            sync_vals[field_name] = value.id
                        else:
                            # For other Many2one fields, try to get remote_id or use local ID
                            if hasattr(value, 'remote_id') and value.remote_id:
                                sync_vals[field_name] = value.remote_id
                            else:
                                sync_vals[field_name] = value.id
                    else:
                        sync_vals[field_name] = False
                        
                # Handle Many2many fields
                elif field.type == 'many2many':
                    if value:
                        # For many2many, we need to get remote IDs for each record
                        remote_ids = []
                        for record in value:
                            if hasattr(record, 'remote_id') and record.remote_id:
                                remote_ids.append(record.remote_id)
                            else:
                                remote_ids.append(record.id)
                        sync_vals[field_name] = [(6, 0, remote_ids)]
                    else:
                        sync_vals[field_name] = False
                        
                # Handle date and datetime fields
                elif field.type in ('date', 'datetime'):
                    if value and hasattr(value, 'strftime'):
                        if field.type == 'datetime':
                            sync_vals[field_name] = value.strftime('%Y-%m-%d %H:%M:%S')
                        else:
                            sync_vals[field_name] = value.strftime('%Y-%m-%d')
                    else:
                        sync_vals[field_name] = value
                        
                # Handle other field types
                else:
                    sync_vals[field_name] = value
                    
            except Exception as e:
                _logger.warning(f"⚠️ Skipping field {field_name} due to error: {str(e)}")
                continue
                
        _logger.info(f"🔄 Analytic account sync vals: {list(sync_vals.keys())}")
        return sync_vals
