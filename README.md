# 🔄 Odoo Sync Connector - Production-Ready Bidirectional Synchronization

## 🎯 **Overview**

This module provides **real-time, bidirectional synchronization** between Odoo Enterprise and Community instances for:
- ✅ Projects (`project.project`)
- ✅ Tasks (`project.task`) 
- ✅ Stages (`project.task.type`)
- ✅ Timesheets (`account.analytic.line`)
- ✅ Users (`res.users`)
- ✅ Partners (`res.partner`)
- ✅ Employees (`hr.employee`)
- ✅ Project Tags (`project.tags`)

## 🚀 **Key Features**

### **1. True Bidirectional Sync**
- **Create**: Records created on either side instantly appear on the other
- **Update**: Changes made anywhere are immediately reflected everywhere
- **Delete**: Deletions are synchronized in real-time
- **Bidirectional ID Linking**: Each record knows both its local ID and remote ID

### **2. Production-Grade Performance**
- **Optimized RPC calls**: Reduced timeout from 30s to 10s with retry logic
- **Smart throttling**: Prevents sync storms with 3s locks and 1s throttles
- **Circuit breaker pattern**: Auto-disables sync on connection issues
- **Exponential backoff**: Intelligent retry with 1s, 2s delays
- **Binary field filtering**: Skips non-serializable fields automatically
- **Caching**: Stage and tag lookups cached for performance

### **3. Advanced User Management**
- **Auto-portal user creation**: Customers automatically get portal access
- **Smart user mapping**: Handles Enterprise ↔ Community user ID differences
- **Flexible email handling**: Auto-generates emails when missing
- **Duplicate prevention**: Prevents multiple contacts for same user
- **Context-aware creation**: Different user types based on context

### **4. Robust Error Handling**
- **Connection error handling**: Graceful handling of server overload
- **Validation error recovery**: Retry mechanisms for failed operations
- **Emergency brake**: Prevents infinite sync loops (5 syncs per 5 minutes)
- **Comprehensive logging**: Detailed logs for debugging and monitoring
- **Consistency checking**: Built-in tools to verify sync integrity

### **5. Portal Integration**
- **Project portal**: Customers can view their projects and tasks
- **Task assignment**: Portal users can be assigned to tasks
- **Breadcrumb navigation**: User-friendly portal interface
- **Access control**: Flexible permissions for portal users

## 🏗️ **Architecture**

### **Core Components**

1. **SyncConfig Model** (`sync_config.py`)
   - Stores remote server connection details
   - Handles API authentication
   - Provides RPC call methods with retry logic

2. **SyncHelper Class** (`sync_helper/__init__.py`)
   - Unified facade for all sync operations
   - User and employee existence checking
   - Bidirectional ID linking logic
   - Consistency checking utilities

3. **Specialized Sync Classes**
   - `TaskSync`: Project task synchronization with user mapping
   - `UserSync`: User creation and management
   - `PartnerSync`: Partner/contact synchronization
   - `EmployeeSync`: Employee record synchronization
   - `ProjectSync`: Project synchronization
   - `TimesheetSync`: Timesheet synchronization

4. **Extended Models** (All project/timesheet models)
   - Added `remote_id`, `last_sync`, `sync_source` fields
   - Override `create`, `write`, `unlink` methods
   - Automatic sync triggering with performance optimizations

### **Sync Flow**

```
Local Record Created
        ↓
Check sync_source & skip_sync context
        ↓
Apply throttling (3s lock, 1s throttle)
        ↓
Create on Remote Server (with skip_sync=True)
        ↓
Update Local Record with Remote ID
        ↓
Update Remote Record with Local ID
        ↓
✅ Bidirectional Link Established
```

## 🔧 **Installation & Setup**

### **1. Install the Module**
```bash
# Copy to your addons directory
cp -r odoo_sync_connector /opt/odoo18/odoo18-custom-addons/

# Install in Odoo
# Go to Apps → Update Apps List → Search "Odoo Sync Connector" → Install
```

### **2. Configure Both Servers**

**On Server A (e.g., Enterprise):**
1. Go to **Odoo Sync > Server Configurations**
2. Create new configuration:
   - **Name**: Community Server
   - **URL**: `https://your-community-server.com`
   - **Database**: `your_community_db`
   - **Username**: `admin`
   - **API Key**: `your_api_key`
   - **User ID**: `2` (or your user ID)
   - **Active**: ✅

**On Server B (e.g., Community):**
1. Repeat the same process pointing to Server A

### **3. Test the Connection**
- Click **"Test Connection"** button
- Should show "Connected" status
- Click **"Check Sync Consistency"** to verify bidirectional links

## 📊 **How It Works**

### **Creating a Project with Customer**

1. **User creates project in Enterprise**
   ```
   Enterprise: project.create({
       'name': 'My Project',
       'partner_id': customer_partner_id
   })
   ```

2. **Auto-user creation triggers**
   ```
   Enterprise: Check if customer has portal user
   Enterprise: Create portal user if missing
   Enterprise: Link user to partner
   ```

3. **Sync triggers automatically**
   ```
   Enterprise → Community: create({
       'name': 'My Project', 
       'sync_source': 'local',
       'partner_id': remote_partner_id
   })
   ```

4. **Bidirectional linking established**
   ```
   Enterprise: remote_id = 123 (Community's ID)
   Community: remote_id = 456 (Enterprise's ID)
   ```

### **Creating a Task with Assignees**

1. **User creates task with assignees**
   ```
   Enterprise: task.create({
       'name': 'Task 1',
       'user_ids': [(6, 0, [user1_id, user2_id])]
   })
   ```

2. **User mapping occurs**
   ```
   Enterprise: Map local user IDs to remote user IDs
   Enterprise: user1_id (local) → user1_remote_id
   Enterprise: user2_id (local) → user2_remote_id
   ```

3. **Task synced with mapped users**
   ```
   Enterprise → Community: create({
       'name': 'Task 1',
       'user_ids': [(6, 0, [user1_remote_id, user2_remote_id])]
   })
   ```

### **Performance Optimizations**

1. **Throttling prevents sync storms**
   ```
   Task sync request → Check throttle (3s lock)
   If locked: Wait 1s and retry
   If available: Proceed with sync
   ```

2. **Retry logic handles failures**
   ```
   RPC call fails → Wait 1s → Retry
   RPC call fails again → Wait 2s → Retry
   Max retries exceeded → Disable sync temporarily
   ```

3. **Binary field filtering**
   ```
   Sync values → Filter out binary fields
   Only sync JSON-serializable data
   Skip images, attachments, etc.
   ```

## 🔍 **Monitoring & Debugging**

### **Logs**
Check Odoo logs for sync activity:
```bash
tail -f /var/log/odoo18/odoo18.log | grep "sync"
```

### **Performance Logs**
The sync connector provides detailed performance information:
- `🔄 Retry attempt 1/2 after 1s delay`
- `⏰ Timeout on attempt 1, will retry...`
- `🚨 Connection refused - server overloaded, disabling sync immediately`
- `🔧 Skipping binary field image_1920 (bytes data not JSON serializable)`

### **User Creation Logs**
Track automatic user creation:
- `🔍 Checking if partner 'John Doe' needs portal user...`
- `✅ Created portal user 'john.doe@example.com' for partner 'John Doe'`
- `⚠️ Partner 'John Doe' already has user, skipping creation`

### **Sync Consistency Check**
Use the built-in consistency checker:
1. Go to **Odoo Sync > Server Configurations**
2. Click **"Check Sync Consistency"**
3. Review any inconsistencies reported

### **Common Log Messages**
- `✅ Created project.project remotely with ID 123 and established bidirectional link`
- `✅ Updated project.task remotely (ID 456, sync_source: local)`
- `🗑️ Deleted project.project remotely (ID 123, sync_source: local)`
- `⚠️ Field 'documents_folder_id' does not exist on remote project.project, skipping`
- `🔄 Throttling sync for project.task - waiting 1s before retry`

## 🛠️ **Troubleshooting**

### **Issue: Sync Storm / Connection Refused**
```
ERROR: Connection refused - server overloaded
```
**Solution**: 
- Sync is automatically disabled for 10 minutes
- Check server load and network connectivity
- Reduce sync frequency if needed

### **Issue: Timeout Errors**
```
ERROR: Read timed out after 10s
```
**Solution**: 
- Automatic retry with exponential backoff
- Check network connectivity and server performance
- Consider increasing timeout if consistently slow

### **Issue: User Mapping Failures**
```
WARNING: Could not map user 'John Doe', skipping
```
**Solution**: 
- Check if user exists on remote server
- Verify email addresses match
- Check user creation permissions

### **Issue: Portal User Not Created**
```
Customer created but no portal user
```
**Solution**: 
- Check if partner is marked as customer
- Verify email address is present
- Check portal user creation permissions

### **Issue: Emergency Brake Triggered**
```
WARNING: Emergency brake: project.task synced 5 times - stopping
```
**Solution**: 
- Wait 5 minutes for automatic reset
- Check for sync loops in logs
- Verify skip_sync context is working

## 🔒 **Security Considerations**

- **API Keys**: Use strong, unique API keys
- **Network**: Ensure secure connection between servers
- **Access Rights**: Limit sync configuration access to administrators
- **Data Privacy**: Be aware of data being synchronized
- **User Permissions**: Portal users have limited access to their projects only

## 📈 **Performance**

- **Real-time**: Sync happens immediately on record changes
- **Lightweight**: No cron jobs or background processes
- **Efficient**: Only syncs changed fields, skips binary data
- **Scalable**: Can handle hundreds of records per minute
- **Throttled**: Prevents server overload with intelligent throttling
- **Resilient**: Auto-recovery from temporary failures

## 🚀 **Advanced Features**

### **Auto-Portal User Creation**
Customers automatically get portal access when:
- Created from a project context
- Marked as customer with valid email
- Linked to a project

### **Smart User Mapping**
Handles Enterprise ↔ Community user ID differences:
- Searches by login first
- Falls back to email search
- Creates users if missing
- Maps assignees correctly

### **Flexible Email Handling**
- Auto-generates emails from names if missing
- Handles various email formats
- Validates email addresses before user creation

### **Custom Sync Fields**
Override `_prepare_sync_vals()` in any model to customize which fields sync:

```python
def _prepare_sync_vals(self):
    return {
        'name': self.name,
        'description': self.description,
        'custom_field': self.custom_field,
        # Add any fields you want to sync
    }
```

### **Sync Consistency Monitoring**
```python
# Check specific model
inconsistent = SyncHelper.check_sync_consistency(env, 'project.project')

# Check all models
config = env['sync.config'].search([('active', '=', True)], limit=1)
config.check_sync_consistency()
```

## 🎉 **Success Indicators**

When everything is working correctly, you should see:

1. **Immediate sync**: Records appear on both sides within seconds
2. **Bidirectional updates**: Changes from either side sync to the other
3. **No duplicates**: Each record exists only once per server
4. **Consistent logs**: Success messages in the logs
5. **Consistency check passes**: No errors when checking sync integrity
6. **Portal users created**: Customers automatically get portal access
7. **User mapping works**: Task assignees sync correctly between servers
8. **Performance logs**: Throttling and retry messages when needed

## 📞 **Support**

For issues or questions:
1. Check the logs first
2. Run the consistency checker
3. Verify configuration on both servers
4. Test with simple records first (projects before complex tasks)
5. Check user creation and mapping logs
6. Verify portal user creation is working

---

**🎯 This module provides enterprise-grade, production-ready bidirectional synchronization between Odoo instances with full loop prevention, performance optimizations, automatic user management, and portal integration.**