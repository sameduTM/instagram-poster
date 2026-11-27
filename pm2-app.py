from pm2 import PM2Manager

pm2 = PM2Manager()

app = pm2.start_app("app.py", name="ig-auto-poster", instaces=2)
print(f"Started {app.name} with {app.instances} instances")

processes = pm2.list_processes()
for process in processes:
    print(f"{process.name}: {process.status.value}- {process.memory_usage_human}")

