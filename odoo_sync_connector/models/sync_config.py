# -*- coding: utf-8 -*-
from odoo import models, fields, _
from odoo.exceptions import UserError
import requests
import logging

_logger = logging.getLogger(__name__)

class SyncConfig(models.Model):
    _name = 'sync.config'
    _description = 'Sync Server Configuration'
    _rec_name = 'name'

    name = fields.Char(required=True, default='Remote Odoo Server')
    url = fields.Char(required=True, help="Base URL of the remote Odoo instance (e.g. https://example.odoo.com)")
    database = fields.Char(required=True)
    username = fields.Char(required=True)
    api_key = fields.Char(required=True, help="API key for authentication")
    uid = fields.Integer(required=True, help="User ID of the remote user (visible in URL)")
    active = fields.Boolean(default=True)

    connection_status = fields.Selection([
        ('not_tested', 'Not Tested'),
        ('connected', 'Connected'),
        ('error', 'Error')
    ], default='not_tested', readonly=True)
    error_message = fields.Text(readonly=True)

    def test_connection(self):
        """Test API connection using JSON-RPC."""
        self.ensure_one()
        try:
            response = requests.post(
                f"{self.url}/jsonrpc",
                json={
                    'jsonrpc': '2.0',
                    'method': 'call',
                    'params': {
                        'service': 'common',
                        'method': 'authenticate',
                        'args': [self.database, self.username, self.api_key, {}],
                    },
                    'id': 1
                },
                headers={'Content-Type': 'application/json'},
                timeout=10
            )
            result = response.json()
            if result.get('result'):
                self.connection_status = 'connected'
                self.error_message = False
            else:
                raise UserError("Authentication failed.")
        except Exception as e:
            self.connection_status = 'error'
            self.error_message = str(e)
            raise UserError(_("Connection failed: %s") % e)

    def rpc_call(self, model, method, *args):
        """Make a JSON-RPC call to the remote server."""
        self.ensure_one()
        payload = {
            'jsonrpc': '2.0',
            'method': 'call',
            'params': {
                'service': 'object',
                'method': 'execute_kw',
                'args': [self.database, self.uid, self.api_key, model, method, list(args)]
            },
            'id': 1
        }
        try:
            response = requests.post(f"{self.url}/jsonrpc", json=payload, headers={'Content-Type': 'application/json'}, timeout=60)
            result = response.json()
            if 'error' in result:
                raise UserError(result['error']['data'].get('message', 'RPC Error'))
            return result.get('result')
        except Exception as e:
            _logger.error(f"RPC call failed: {e}")
            raise UserError(_("RPC call failed: %s") % e)

    def check_sync_consistency(self):
        """Check consistency of all synced records."""
        self.ensure_one()
        from .sync_helper import SyncHelper
        
        models_to_check = ['project.project', 'project.task', 'project.task.type', 'account.analytic.line']
        all_inconsistent = []
        
        for model_name in models_to_check:
            inconsistent = SyncHelper.check_sync_consistency(self.env, model_name)
            all_inconsistent.extend([(model_name, item) for item in inconsistent])
        
        if all_inconsistent:
            message = f"Found {len(all_inconsistent)} inconsistent sync records:\n"
            for model_name, item in all_inconsistent:
                message += f"  {model_name} ID {item['local_id']} → Remote ID {item['remote_id']}: {item['issue']}\n"
            raise UserError(message)
        else:
            raise UserError("✅ All synced records have consistent bidirectional links!")

    def get_field_mapping_stats(self):
        """Get field mapping statistics for all synced models."""
        self.ensure_one()
        from .sync_helper import SyncHelper
        
        models_to_check = ['project.project', 'project.task', 'project.task.type', 'account.analytic.line']
        stats = {}
        
        for model_name in models_to_check:
            stats[model_name] = SyncHelper.get_field_mapping_stats(self.env, model_name)
        
        # Create a summary message
        message = "📊 Dynamic Field Mapping Statistics:\n\n"
        for model_name, stat in stats.items():
            if 'error' in stat:
                message += f"❌ {model_name}: {stat['error']}\n"
            else:
                message += f"✅ {model_name}:\n"
                message += f"   • Total fields: {stat['total_local_fields']} local, {stat['total_remote_fields']} remote\n"
                message += f"   • Common fields: {stat['common_fields']} ({stat['coverage_percentage']}% coverage)\n"
                message += f"   • Missing on remote: {stat['missing_fields']} fields\n"
                message += f"   • Remote-only fields: {stat['remote_only_fields']} fields\n"
                if stat['missing_fields_list']:
                    message += f"   • Missing fields: {', '.join(stat['missing_fields_list'][:5])}"
                    if len(stat['missing_fields_list']) > 5:
                        message += f" (and {len(stat['missing_fields_list']) - 5} more)"
                    message += "\n"
                message += "\n"
        
        raise UserError(message)

    def clear_field_cache(self):
        """Clear the field cache to force fresh field validation."""
        self.ensure_one()
        from .sync_helper import SyncHelper
        SyncHelper.clear_field_cache(self.env)
        raise UserError("✅ Field cache cleared successfully!")

    def clear_sync_tracking(self):
        """Clear sync tracking to reset loop prevention mechanisms."""
        self.ensure_one()
        from .sync_helper import SyncHelper
        SyncHelper.clear_sync_tracking(self.env)
        raise UserError("✅ Sync tracking cleared successfully!")

    def get_remote_database_schema(self):
        """Get detailed remote database schema for all synced models."""
        self.ensure_one()
        from .sync_helper import SyncHelper
        
        models_to_check = ['project.project', 'project.task', 'project.task.type', 'account.analytic.line']
        schema_info = {}
        
        for model_name in models_to_check:
            schema_info[model_name] = SyncHelper.get_remote_database_schema(self.env, model_name)
        
        # Create a detailed schema report
        message = "🗄️ Remote Database Schema Information:\n\n"
        for model_name, schema in schema_info.items():
            if 'error' in schema:
                message += f"❌ {model_name}: {schema['error']}\n\n"
            else:
                message += f"✅ {model_name}:\n"
                message += f"   • Total fields in remote database: {schema['total_fields']}\n"
                message += f"   • Field names: {', '.join(schema['field_names'][:10])}"
                if len(schema['field_names']) > 10:
                    message += f" (and {len(schema['field_names']) - 10} more)"
                message += "\n\n"
        
        raise UserError(message)
