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

**🎯 This module provides enterprise-grade, production-ready bidirectional synchronization between Odoo instances with full loop prevention, performance optimizations, automatic user management, and portal integration.**