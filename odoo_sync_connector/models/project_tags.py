# -*- coding: utf-8 -*-
from odoo import models, fields, api
from psycopg2 import IntegrityError
from .sync_mixin import SyncMixin
import logging

_logger = logging.getLogger(__name__)

class ProjectTags(models.Model, SyncMixin):
    _inherit = 'project.tags'
    
    # SyncMixin provides: remote_id, last_sync, sync_source fields automatically
    
    # Add sync lock fields directly to prevent database errors
    sync_lock = fields.Boolean(default=False, copy=False, help="Prevents sync loops")
    sync_lock_time = fields.Datetime(copy=False, help="Timestamp when sync lock was set")
    
    # Override sync_source to use Char instead of Selection for compatibility
    sync_source = fields.Char(copy=False, help="Indicates if this record was created locally or synced from remote")

    @api.model_create_multi
    def create(self, vals_list):
        """Create project tags with sync support."""
        # Create sequentially to de-duplicate locally and avoid unique errors
        created_records = self.browse()
        for incoming_vals in vals_list:
            record = self._create_single_tag(incoming_vals)
            created_records |= record

        # Sync created records
        for record in created_records:
            if self._should_sync_record(record, {}):
                self._sync_record(record, {})
        
        return created_records
    
    def _create_single_tag(self, vals):
        """Create a single tag with deduplication."""
        vals = dict(vals or {})
        if 'name' in vals:
            vals['name'] = self._clean_tag_name_from_vals(vals['name'])
        
        # De-duplicate locally by name before creating
        existing = self.search([('name', '=', vals.get('name'))], limit=1)
        if existing:
            return existing
        else:
            try:
                return super(ProjectTags, self).create([vals])[0]
            except IntegrityError:
                # Another txn inserted the same name concurrently
                self.env.cr.rollback()
                record = self.search([('name', '=', vals.get('name'))], limit=1)
                if not record:
                    raise
                return record
    
    # _should_sync_record is now provided by SyncMixin automatically!
    
    # _sync_record is now provided by SyncMixin automatically!
    
    def _link_existing_remote_tag(self, record, remote_tag):
        """Link to existing remote tag."""
        record.with_context(skip_sync=True).write({
            'remote_id': remote_tag['id'],
            'sync_source': 'remote',
            'last_sync': fields.Datetime.now()
        })
        _logger.info(f"✅ Tag '{record.name}' already exists on remote (ID: {remote_tag['id']}) - linked")
    
    def _create_remote_tag(self, record, sync_vals):
        """Create tag on remote server."""
        tag_name = sync_vals['name']
        _logger.info(f"🆕 Creating tag '{tag_name}' on remote server...")
        
        # Use shorter timeout for tag creation
        remote_id = self.SyncHelper.rpc_with_context(self.env, 'project.tags', 'create', 
            [sync_vals], {'skip_sync': True, 'from_sync': True}, timeout=5)
        
        if remote_id:
            record.with_context(skip_sync=True).write({
                'remote_id': remote_id,
                'sync_source': 'local',
                'last_sync': fields.Datetime.now()
            })
            _logger.info(f"✅ Tag '{tag_name}' created on remote (ID: {remote_id})")
        else:
            _logger.warning(f"⚠️ Failed to create tag '{tag_name}' on remote")

    def write(self, vals):
        """Update project tags with sync support."""
        res = super().write(vals)
        
        # CRITICAL: Only sync if this is NOT from a sync operation
        # This prevents bidirectional sync loops
        if self.env.context.get('from_sync') or self.env.context.get('skip_sync'):
            _logger.info(f"⏭️ Skipping sync for project tag update (from_sync or skip_sync context)")
            return res
        
        # Skip remote sync for internal/linking fields
        skip_keys = {'remote_id', 'sync_source', 'last_sync', 'write_date', 'write_uid'}
        if not vals or set(vals.keys()).issubset(skip_keys):
            return res
        
        for rec in self:
            if self._should_sync_update(rec):
                self._sync_update_record(rec, vals)
        
        return res
    
    # All sync methods (create, write, unlink, _should_sync_update, etc.) 
    # are now provided by SyncMixin automatically!

    def _prepare_sync_vals(self):
        # Extract clean tag name (handle both string and dict formats)
        tag_name = self._get_clean_tag_name()
        
        return {
            'name': tag_name,  # Use clean string name
            'color': self.color if hasattr(self, 'color') else 0,
        }
    
    def _get_clean_tag_name(self):
        """Extract clean tag name from various formats."""
        tag_name = self.name
        
        # Handle JSON format like {"en_US": "oct20-5"}
        if isinstance(tag_name, dict):
            if tag_name:
                # Get the first value from the dict
                tag_name = list(tag_name.values())[0]
            else:
                tag_name = str(self.id)
        
        # Handle other non-string formats
        elif not isinstance(tag_name, str):
            tag_name = str(tag_name)
        
        # Ensure it's a clean string
        if not tag_name or not tag_name.strip():
            tag_name = f"tag_{self.id}"
        
        return tag_name.strip()
    
    def _clean_tag_name_from_vals(self, tag_name):
        """Clean tag name from vals (same logic as _get_clean_tag_name)."""
        # Handle JSON format like {"en_US": "oct20-6"}
        if isinstance(tag_name, dict):
            if tag_name:
                # Get the first value from the dict
                tag_name = list(tag_name.values())[0]
            else:
                tag_name = "untitled_tag"
        
        # Handle other non-string formats
        elif not isinstance(tag_name, str):
            tag_name = str(tag_name)
        
        # Ensure it's a clean string
        if not tag_name or not tag_name.strip():
            tag_name = "untitled_tag"
        
        return tag_name.strip()
