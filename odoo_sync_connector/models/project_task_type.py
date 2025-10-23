# -*- coding: utf-8 -*-
from odoo import models, fields, api
from .sync_mixin import SyncMixin
import logging

_logger = logging.getLogger(__name__)

class ProjectTaskType(models.Model, SyncMixin):
    _inherit = 'project.task.type'
    
    # SyncMixin provides: remote_id, last_sync, sync_source fields automatically
    
    # Add sync lock fields directly to prevent database errors
    sync_lock = fields.Boolean(default=False, copy=False, help="Prevents sync loops")
    sync_lock_time = fields.Datetime(copy=False, help="Timestamp when sync lock was set")
    
    # Override sync_source to use Char instead of Selection for compatibility
    sync_source = fields.Char(copy=False, help="Indicates if this record was created locally or synced from remote")
    
    is_synced_to_remote = fields.Boolean(default=False, copy=False,
                                       help="Technical field to prevent duplicate sync operations")
    
    # All sync methods (create, write, unlink, _should_sync_record, etc.) 
    # are now provided by SyncMixin automatically!

    @api.model_create_multi
    def create(self, vals_list):
        """Create project task types with sync support."""
        _logger.info("🧩 Creating Project Task Type(s)...")
        records = super().create(vals_list)
        
        for record, vals in zip(records, vals_list):
            if self._should_sync_record(record, vals):
                self._sync_record(record, vals)
        
        return records
    
    def _should_sync_record(self, record, vals):
        """Check if record should be synced."""
        # Skip if created from remote sync
        if (vals.get('_sync_operation') or 
            self.env.context.get('from_sync') or 
            vals.get('sync_source') == 'remote'):
            _logger.info(f"⏭️ Skipping sync for {record.name} (created from remote sync)")
            record.sync_source = 'remote'
            return False
        
        # Skip if explicitly marked to skip
        if self.env.context.get('skip_sync') and not self.env.context.get('force_sync'):
            _logger.info(f"⏭️ Skipping sync for {record.name} (skip_sync context)")
            return False
        
        return True
    
    def _sync_record(self, record, vals):
        """Sync a single record."""
        try:
            project = self._get_project_for_sync(record)
            if not project:
                return
            
            if not self._validate_sync_config(project):
                return
            
            if self._is_already_synced(record):
                return
            
            self._perform_sync(record, project)
            
        except Exception as e:
            _logger.error(f"❌ Sync failed for task type '{record.name}': {e}")
    
    def _get_project_for_sync(self, record):
        """Get the project for sync operation."""
        # Get project from context or relation
        project_id = (
            self.env.context.get('active_id')
            if self.env.context.get('active_model') == 'project.project'
            else self.env.context.get('default_project_id')
        )
        
        if not project_id and hasattr(record, 'project_ids') and record.project_ids:
            project_id = record.project_ids[0].id
        
        if not project_id:
            _logger.warning(f"⚠️ No active project context found for {record.name}, skipping sync")
            return None
        
        project = self.env['project.project'].browse(project_id)
        if not project.exists():
            _logger.warning(f"⚠️ Project {project_id} not found for {record.name}, skipping sync")
            return None
        
        if not project.remote_id:
            _logger.warning(f"⚠️ Project '{project.name}' has no remote_id, skipping sync for {record.name}")
            return None
        
        return project
    
    def _validate_sync_config(self, project):
        """Validate sync configuration."""
        edition = self.SyncHelper.get_odoo_edition(self.env)
        
        if edition == "Enterprise":
            if hasattr(project, 'sync_config_id') and project.sync_config_id:
                _logger.info(f"🏢 Using project-specific sync config from '{project.name}'")
                return True
            else:
                _logger.info(f"⏭️ Project '{project.name}' has no sync configuration, skipping sync")
                return False
        else:
            active_config = self.env['sync.config'].search([('active', '=', True)], limit=1)
            if not active_config:
                _logger.info(f"⏭️ No active global sync configuration found, skipping sync")
                return False
            return True
    
    def _is_already_synced(self, record):
        """Check if record is already synced."""
        if record.is_synced_to_remote or record.remote_id:
            _logger.info(f"⏭️ Task type '{record.name}' already synced (remote_id={record.remote_id}), skipping")
            return True
        return False
    
    def _perform_sync(self, record, project):
        """Perform the actual sync operation."""
        remote_project_id = project.remote_id
        
        # Check if stage already exists on remote
        existing_remote = self._find_existing_remote_stage(record, remote_project_id)
        if existing_remote:
            self._link_existing_remote_stage(record, existing_remote)
            return
        
        # Create new stage on remote
        self._create_remote_stage(record, remote_project_id)
    
    def _find_existing_remote_stage(self, record, remote_project_id):
        """Find existing remote stage."""
        domain = [('name', '=', record.name), ('project_ids', 'in', [remote_project_id])]
        return self.SyncHelper.rpc(
            self.env,
            'project.task.type',
            'search_read',
            [domain, ['id']]
        )
    
    def _link_existing_remote_stage(self, record, existing_remote):
        """Link to existing remote stage."""
        remote_id = existing_remote[0]['id']
        record.write({
            'remote_id': remote_id,
            'is_synced_to_remote': True,
            'sync_source': 'local',
            'last_sync': fields.Datetime.now(),
        })
        _logger.info(f"🔗 Linked existing remote stage '{record.name}' (remote_id={remote_id})")
    
    def _create_remote_stage(self, record, remote_project_id):
        """Create new stage on remote."""
        sync_vals = record._prepare_sync_vals()
        if 'project_ids' not in sync_vals or not sync_vals['project_ids']:
            sync_vals['project_ids'] = [(6, 0, [remote_project_id])]
        
        _logger.info(f"🚀 Syncing new stage '{record.name}' to remote (project_id={remote_project_id})")
        
        remote_id = self.SyncHelper.sync_create(record.env, record, sync_vals)
        if remote_id:
            rid = remote_id[0] if isinstance(remote_id, (list, tuple)) else remote_id
            record.write({
                'remote_id': rid,
                'is_synced_to_remote': True,
                'sync_source': 'local',
                'last_sync': fields.Datetime.now(),
            })
            _logger.info(f"✅ Successfully synced '{record.name}' → remote_id={rid}")
        else:
            _logger.warning(f"⚠️ Sync failed for '{record.name}' - remote_id is None")

    def write(self, vals):
        """Update project task types with sync support."""
        res = super().write(vals)
        
        # CRITICAL: Only sync if this is NOT from a sync operation
        # This prevents bidirectional sync loops
        if self.env.context.get('from_sync') or self.env.context.get('skip_sync'):
            _logger.info(f"⏭️ Skipping sync for task type update (from_sync or skip_sync context)")
            return res
        
        for rec in self:
            if self._should_sync_update(rec, vals):
                self._sync_update_record(rec, vals)
        
        return res
    
    def _should_sync_update(self, record, vals):
        """Check if record should be synced on update."""
        # Skip if from sync context
        if self.env.context.get('from_sync'):
            _logger.info(f"⏭️ Skipping sync update for {record._name} '{record.name}' (from_sync context)")
            return False
        
        # Skip if record is from remote sync
        if hasattr(record, 'sync_source') and record.sync_source == 'remote':
            _logger.info(f"⏭️ Skipping sync update for {record._name} '{record.name}' (sync_source=remote)")
            return False
        
        # Skip if sync is disabled globally
        if hasattr(self.env, '_sync_disabled') and self.env._sync_disabled:
            _logger.info(f"⏭️ Sync disabled globally, skipping {record._name} '{record.name}'")
            return False
        
        # Skip if emergency brake is triggered
        if self._is_emergency_brake_triggered(record):
            return False
        
        return True
    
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
    
    def _sync_update_record(self, record, vals):
        """Sync a single record update."""
        try:
            self.SyncHelper.sync_update(self.env, record, vals)
        except Exception as e:
            _logger.error(f"❌ Sync update failed for {record._name} '{record.name}': {e}")

    def unlink(self):
        """Delete project task types with sync support."""
        for rec in self:
            self._sync_delete_record(rec)
        return super().unlink()
    
    def _sync_delete_record(self, record):
        """Sync delete a single record."""
        try:
            self.SyncHelper.sync_delete(self.env, record)
        except Exception as e:
            _logger.error(f"❌ Sync delete failed for {record._name} '{record.name}': {e}")

    def _prepare_sync_vals(self):
        """Prepare sync values for project.task.type."""
        sync_vals = {}
        
        for field_name, field in self._fields.items():
            if self._should_skip_field(field_name, field):
                continue
            
            try:
                value = getattr(self, field_name)
                processed_value = self._process_field_value(field, value, field_name)
                if processed_value is not None:
                    sync_vals[field_name] = processed_value
            except Exception as e:
                _logger.warning(f"⚠️ Could not prepare field '{field_name}' for sync: {e}")
        
        _logger.info(f"🔄 Prepared sync vals for project.task.type: {list(sync_vals.keys())}")
        return sync_vals
    
    def _should_skip_field(self, field_name, field):
        """Check if field should be skipped in sync."""
        skip_fields = [
            'remote_id', 'last_sync', 'sync_source', 'id',
            'create_uid', 'create_date', 'write_uid', 'write_date', 'is_synced_to_remote'
        ]
        
        return (field_name in skip_fields or 
                field.compute or 
                field.related or 
                field.type == 'one2many')
    
    def _process_field_value(self, field, value, field_name):
        """Process field value for sync based on field type."""
        if field.type == 'many2one':
            return self._process_many2one_field(value)
        elif field.type == 'many2many':
            return self._process_many2many_field(value, field_name)
        else:
            return value
    
    def _process_many2one_field(self, value):
        """Process many2one field value."""
        if not value:
            return False
        return value.remote_id if getattr(value, 'remote_id', False) else value.id
    
    def _process_many2many_field(self, value, field_name):
        """Process many2many field value."""
        if not value:
            return [(6, 0, [])]
        
        remote_ids = []
        _logger.debug(f"🔍 Processing many2many field '{field_name}': {value}")
        
        for v in value:
            _logger.debug(f"🔍 Processing many2many item: {v} (remote_id: {getattr(v, 'remote_id', 'NO_REMOTE_ID')})")
            if getattr(v, 'remote_id', False):
                remote_ids.append(v.remote_id)
            else:
                remote_ids.append(v.id)
        
        _logger.debug(f"🔍 Processed many2many field '{field_name}': {value} -> remote_ids: {remote_ids}")
        return [(6, 0, remote_ids)]
