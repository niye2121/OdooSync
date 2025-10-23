# -*- coding: utf-8 -*-

def migrate(cr, version):
    """Add sync fields to related models."""
    
    # Add sync fields to res.partner
    cr.execute("""
        ALTER TABLE res_partner 
        ADD COLUMN IF NOT EXISTS remote_id INTEGER,
        ADD COLUMN IF NOT EXISTS last_sync TIMESTAMP,
        ADD COLUMN IF NOT EXISTS sync_source VARCHAR(20) DEFAULT 'local'
    """)
    
    # Add sync fields to res.users
    cr.execute("""
        ALTER TABLE res_users 
        ADD COLUMN IF NOT EXISTS remote_id INTEGER,
        ADD COLUMN IF NOT EXISTS last_sync TIMESTAMP,
        ADD COLUMN IF NOT EXISTS sync_source VARCHAR(20) DEFAULT 'local'
    """)
    
    # Add indexes for better performance
    cr.execute("""
        CREATE INDEX IF NOT EXISTS idx_res_partner_remote_id ON res_partner(remote_id);
        CREATE INDEX IF NOT EXISTS idx_res_users_remote_id ON res_users(remote_id);
    """)
