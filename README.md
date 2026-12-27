# SmartTaskMonitor
<b>Small Tray-Icons for Task-Bar next to your clock: Drives, CPU, GPU, Network or a small overlay window</b><br>
selfrunning no install!
<br>
=> only Windows! (Nvidia and AMD GPU)<br><br>

exe downlaod -> "releases"<br>
https://github.com/kalle07/SmartTaskMonitor/releases/download/_v1/SmartTaskMonitor.exe<br>

* Read / Write - Detection on your Hard Drives(Partitions)<br>
* CPU - Usage<br>
* RAM - Usage<br>
* GPU - Usage<br>
* VRAM - Usage<br>
* GPU Temperature<br>
* Network - download/upload<br>
-> Update once per 2 second<br>
-> hover over<br>
-> right click - Exit or Restart<br><br>

overlay option look this: (depending on hard drives/partitions, Network, GPU)<br>
<img width="283" height="263" alt="grafik" src="https://github.com/user-attachments/assets/08e5e87d-8a2c-4f84-880c-eaffb3765796" /><br>
or enlarged tray icons look like this: (depending on hard drives/partitions, Network, GPU)<br>
<img width="720" height="224" alt="grafik" src="https://github.com/user-attachments/assets/77123810-4938-452a-a4cf-7a6ba2eabcc2" />
<br><br>
At start you can choose:<br>
<img width="622" height="661" alt="grafik" src="https://github.com/user-attachments/assets/bb7a0a9d-45d3-4cc5-b99f-1750ad4a8e98" />

<br>
<br>
SmartTaskMonitor is a Windows-only utility designed to monitor various hardware parameters on your system. It tracks disk read/write activity, CPU usage, RAM usage, and GPU information, including VRAM usage and GPU temperature. The tool also monitors network activity (download/upload rates) across all connected network adapters. The software updates its metrics once per second and displays them in the system tray with icons that indicate the status of your hardware (e.g., color-coded for disk activity).
<br><br>

Start Exe or via python
```
*folder of your choice*
py -3.11 -m venv .venv
.venv\Scripts\activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python main.py
```

GPU should be work with multi GPUs if Nvidia or AMD. 
Network should be work with all active network adapters (in tray-icon no name, but with mouse hover over you will see).
On start you will see a GUI, you have 10 secons to choose hardware.
<br>

Further work:
* Iam on it to implement to save a config-file for reuse 
<br>

Hints:<br>
Drive threshold 2MB/s (this means that only larger actions are displayed)<br>
red - writing | green - reading | yellow - <read/write><br>
Network start at 0.1kB/s up to GB/s<br>
If you put in autostart, try to delay start 5 to 10sec<br>
<br>
<br>


📥 Downloads: <!--download-count-->003<!--/download-count-->


<br>


<b>=> All at your own risk !!!</b>
