# -*- coding: utf-8 -*-

def migrate(cr, version):
    """Clean up field metadata and add sync fields properly."""
    
    try:
        # First, clean up any existing field metadata that might be causing conflicts
        cr.execute("""
            DELETE FROM ir_model_fields 
            WHERE model IN ('res.users', 'res.partner', 'project.project') 
            AND name IN ('sync_lock', 'sync_lock_time', 'sync_source', 'last_sync', 'remote_id', 'is_syncing')
        """)
        
        # Clean up any existing model data
        cr.execute("""
            DELETE FROM ir_model_data 
            WHERE model IN ('res.users', 'res.partner', 'project.project') 
            AND name LIKE '%sync_%'
        """)
    except Exception as e:
        # If cleanup fails, continue with field creation
        print(f"Warning: Could not clean up metadata: {e}")
        pass
    
    # Now add the fields to the database
    # Add sync fields to res_partner
    cr.execute("""
        ALTER TABLE res_partner 
        ADD COLUMN IF NOT EXISTS sync_lock BOOLEAN DEFAULT FALSE,
        ADD COLUMN IF NOT EXISTS sync_lock_time TIMESTAMP,
        ADD COLUMN IF NOT EXISTS sync_source VARCHAR DEFAULT 'local',
        ADD COLUMN IF NOT EXISTS last_sync TIMESTAMP,
        ADD COLUMN IF NOT EXISTS remote_id INTEGER
    """)
    
    # Add sync fields to res_users
    cr.execute("""
        ALTER TABLE res_users 
        ADD COLUMN IF NOT EXISTS sync_lock BOOLEAN DEFAULT FALSE,
        ADD COLUMN IF NOT EXISTS sync_lock_time TIMESTAMP,
        ADD COLUMN IF NOT EXISTS sync_source VARCHAR DEFAULT 'local',
        ADD COLUMN IF NOT EXISTS last_sync TIMESTAMP,
        ADD COLUMN IF NOT EXISTS remote_id INTEGER
    """)
    
    # Add sync fields to project_project
    cr.execute("""
        ALTER TABLE project_project 
        ADD COLUMN IF NOT EXISTS sync_lock BOOLEAN DEFAULT FALSE,
        ADD COLUMN IF NOT EXISTS sync_lock_time TIMESTAMP,
        ADD COLUMN IF NOT EXISTS sync_source VARCHAR DEFAULT 'local',
        ADD COLUMN IF NOT EXISTS last_sync TIMESTAMP,
        ADD COLUMN IF NOT EXISTS remote_id INTEGER,
        ADD COLUMN IF NOT EXISTS is_syncing BOOLEAN DEFAULT FALSE
    """)
    
    # Add indexes for better performance
    cr.execute("""
        CREATE INDEX IF NOT EXISTS idx_res_partner_remote_id ON res_partner(remote_id);
        CREATE INDEX IF NOT EXISTS idx_res_users_remote_id ON res_users(remote_id);
        CREATE INDEX IF NOT EXISTS idx_project_project_remote_id ON project_project(remote_id);
        CREATE INDEX IF NOT EXISTS idx_res_partner_sync_lock ON res_partner(sync_lock);
        CREATE INDEX IF NOT EXISTS idx_res_users_sync_lock ON res_users(sync_lock);
        CREATE INDEX IF NOT EXISTS idx_project_project_sync_lock ON project_project(sync_lock);
    """)
