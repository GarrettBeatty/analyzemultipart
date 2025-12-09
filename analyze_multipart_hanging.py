#!/usr/bin/env python3
"""
analyze_multipart_hanging.py
Enhanced analyzer specifically for detecting hanging/slow parts in multipart downloads
Focuses on timeline visualization and outlier detection
"""

import re
import sys
from datetime import datetime
from collections import defaultdict
import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
from matplotlib.gridspec import GridSpec
import numpy as np

def detect_download_mode(logfile):
    """Detect whether this is a file download or streaming download"""
    file_mode_markers = 0
    streaming_mode_markers = 0
    
    with open(logfile, 'r', encoding='utf-8') as f:
        for line in f:
            if 'FilePartDataHandler:' in line and 'Successfully wrote' in line:
                file_mode_markers += 1
            if 'BufferedMultipartStream: ReadAsync completed' in line or \
               'PartBufferManager.ReadFromCurrentPart: Read' in line:
                streaming_mode_markers += 1
            
            # Early exit if we have enough evidence
            if file_mode_markers > 5:
                return 'file'
            if streaming_mode_markers > 5:
                return 'streaming'
    
    # Fallback based on what we found
    if file_mode_markers > streaming_mode_markers:
        return 'file'
    elif streaming_mode_markers > 0:
        return 'streaming'
    else:
        return 'unknown'

def parse_timestamps_and_parts(logfile):
    """Parse log file to extract actual timestamps and part completion data"""
    
    # Detect download mode
    mode = detect_download_mode(logfile)
    print(f"Detected download mode: {mode.upper()}")
    
    data = {
        'disk_writes': [],  # Will be renamed to 'parts' for unified handling
        'part_completions': [],
        'http_slot_events': [],
        'buffer_capacity_events': [],
        'start_time': None,
        'end_time': None,
        'unmatched_writes': [],
        'mode': mode
    }
    
    # Track streaming parts in progress
    streaming_parts = {}  # part_num -> {start_time, bytes_accumulated, last_timestamp}
    
    with open(logfile, 'r', encoding='utf-8') as f:
        for line in f:
            # ============ FILE MODE PARSING ============
            # Look for disk write complete messages with timestamps
            # FORMAT: FilePartDataHandler: [Part 45] Successfully wrote 8,388,608 bytes at offset 377,487,360
            file_match = re.search(r'\|(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z)\|.*?FilePartDataHandler:.*?\[Part (\d+)\] Successfully wrote ([\d,]+) bytes at offset ([\d,]+)', line)
            if file_match:
                timestamp_str = file_match.group(1)
                timestamp = datetime.strptime(timestamp_str, '%Y-%m-%dT%H:%M:%S.%fZ')
                part_number = int(file_match.group(2))
                bytes_written = int(file_match.group(3).replace(',', ''))
                offset = int(file_match.group(4).replace(',', ''))
                
                # Store file write event
                data['disk_writes'].append({
                    'timestamp': timestamp,
                    'bytes': bytes_written,
                    'offset': offset,
                    'part': part_number,
                    'duration_s': None,  # Will be calculated from start/end timestamps
                    'throughput_mbs': None,  # Will be calculated from bytes/duration
                    'mode': 'file'
                })
                
                if data['start_time'] is None or timestamp < data['start_time']:
                    data['start_time'] = timestamp
                if data['end_time'] is None or timestamp > data['end_time']:
                    data['end_time'] = timestamp
            
            # FILE MODE: Look for part start messages to calculate duration
            # Format: FilePartDataHandler: [Part 23] Writing 8,388,608 bytes to file at offset 377,487,360
            file_start_match = re.search(r'\|(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z)\|.*?FilePartDataHandler:.*?\[Part (\d+)\] Writing ([\d,]+) bytes to file at offset ([\d,]+)', line)
            if file_start_match:
                timestamp_str = file_start_match.group(1)
                timestamp = datetime.strptime(timestamp_str, '%Y-%m-%dT%H:%M:%S.%fZ')
                part_num = int(file_start_match.group(2))
                
                # Store part start time
                data['part_completions'].append({
                    'timestamp': timestamp,
                    'part': part_num,
                    'type': 'start',
                    'mode': 'file'
                })
            
            # ============ STREAMING MODE PARSING ============
            # Track when parts start being processed
            # Format: PartBufferManager.ReadFromCurrentPart: Expecting part X
            stream_expect_match = re.search(r'\|(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z)\|.*?PartBufferManager\.ReadFromCurrentPart: Expecting part (\d+)', line)
            if stream_expect_match:
                timestamp_str = stream_expect_match.group(1)
                timestamp = datetime.strptime(timestamp_str, '%Y-%m-%dT%H:%M:%S.%fZ')
                part_num = int(stream_expect_match.group(2))
                
                # Initialize tracking for this part if not already started
                if part_num not in streaming_parts:
                    streaming_parts[part_num] = {
                        'start_time': timestamp,
                        'bytes_accumulated': 0,
                        'last_timestamp': timestamp
                    }
                    
                    # Also add to part_completions for compatibility
                    data['part_completions'].append({
                        'timestamp': timestamp,
                        'part': part_num,
                        'type': 'start',
                        'mode': 'streaming'
                    })
                    
                    if data['start_time'] is None or timestamp < data['start_time']:
                        data['start_time'] = timestamp
            
            # Track bytes read from parts
            # Format: BufferedDataSource: [Part X] Read complete (BytesRead=Y, NewPosition=Z, RemainingBytes=W, IsComplete=True/False)
            stream_read_match = re.search(r'\|(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z)\|.*?BufferedDataSource:.*?\[Part (\d+)\] Read complete \(BytesRead=([\d,]+), NewPosition=([\d,]+), RemainingBytes=([\d,]+), IsComplete=(True|False)\)', line)
            if stream_read_match:
                timestamp_str = stream_read_match.group(1)
                timestamp = datetime.strptime(timestamp_str, '%Y-%m-%dT%H:%M:%S.%fZ')
                part_num = int(stream_read_match.group(2))
                bytes_read = int(stream_read_match.group(3).replace(',', ''))
                is_complete = stream_read_match.group(6) == 'True'
                
                # Update or initialize part tracking
                if part_num not in streaming_parts:
                    streaming_parts[part_num] = {
                        'start_time': timestamp,
                        'bytes_accumulated': 0,
                        'last_timestamp': timestamp
                    }
                
                streaming_parts[part_num]['bytes_accumulated'] += bytes_read
                streaming_parts[part_num]['last_timestamp'] = timestamp
                
                # If part is complete, create a completion record
                if is_complete:
                    part_data = streaming_parts[part_num]
                    duration = (timestamp - part_data['start_time']).total_seconds()
                    
                    if duration > 0:
                        throughput_mbs = (part_data['bytes_accumulated'] / (1024 * 1024)) / duration
                    else:
                        throughput_mbs = 0.0
                    
                    data['disk_writes'].append({
                        'timestamp': timestamp,
                        'bytes': part_data['bytes_accumulated'],
                        'offset': None,  # Not applicable for streaming
                        'part': part_num,
                        'duration_s': duration,
                        'throughput_mbs': throughput_mbs,
                        'mode': 'streaming'
                    })
                    
                    # Clean up
                    del streaming_parts[part_num]
                    
                    if data['end_time'] is None or timestamp > data['end_time']:
                        data['end_time'] = timestamp
            
            # Parse HTTP slot events
            # Format: MultipartDownloadManager: [Part X] Waiting for HTTP concurrency slot (Available: A/B)
            http_wait_match = re.search(r'\|(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z)\|.*?MultipartDownloadManager:.*?\[Part (\d+)\] Waiting for HTTP concurrency slot \(Available: (\d+)/(\d+)\)', line)
            if http_wait_match:
                timestamp_str = http_wait_match.group(1)
                timestamp = datetime.strptime(timestamp_str, '%Y-%m-%dT%H:%M:%S.%fZ')
                part_num = int(http_wait_match.group(2))
                available = int(http_wait_match.group(3))
                total = int(http_wait_match.group(4))
                
                data['http_slot_events'].append({
                    'timestamp': timestamp,
                    'part': part_num,
                    'event': 'wait',
                    'available': available,
                    'total': total,
                    'in_use': total - available
                })
                
                if data['start_time'] is None or timestamp < data['start_time']:
                    data['start_time'] = timestamp
                if data['end_time'] is None or timestamp > data['end_time']:
                    data['end_time'] = timestamp
            
            # Format: MultipartDownloadManager: [Part X] HTTP concurrency slot acquired
            http_acquired_match = re.search(r'\|(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z)\|.*?MultipartDownloadManager:.*?\[Part (\d+)\] HTTP concurrency slot acquired', line)
            if http_acquired_match:
                timestamp_str = http_acquired_match.group(1)
                timestamp = datetime.strptime(timestamp_str, '%Y-%m-%dT%H:%M:%S.%fZ')
                part_num = int(http_acquired_match.group(2))
                
                data['http_slot_events'].append({
                    'timestamp': timestamp,
                    'part': part_num,
                    'event': 'acquired',
                    'available': None,  # Will be calculated
                    'total': None,
                    'in_use': None
                })
                
                if data['start_time'] is None or timestamp < data['start_time']:
                    data['start_time'] = timestamp
                if data['end_time'] is None or timestamp > data['end_time']:
                    data['end_time'] = timestamp
            
            # Format: MultipartDownloadManager: [Part X] HTTP concurrency slot released (Available: C/D)
            http_released_match = re.search(r'\|(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z)\|.*?MultipartDownloadManager:.*?\[Part (\d+)\] HTTP concurrency slot released \(Available: (\d+)/(\d+)\)', line)
            if http_released_match:
                timestamp_str = http_released_match.group(1)
                timestamp = datetime.strptime(timestamp_str, '%Y-%m-%dT%H:%M:%S.%fZ')
                part_num = int(http_released_match.group(2))
                available = int(http_released_match.group(3))
                total = int(http_released_match.group(4))
                
                data['http_slot_events'].append({
                    'timestamp': timestamp,
                    'part': part_num,
                    'event': 'released',
                    'available': available,
                    'total': total,
                    'in_use': total - available
                })
                
                if data['start_time'] is None or timestamp < data['start_time']:
                    data['start_time'] = timestamp
                if data['end_time'] is None or timestamp > data['end_time']:
                    data['end_time'] = timestamp
            
            # Parse buffer capacity events
            # Format: PartBufferManager: Waiting for buffer space (Available slots before wait: X)
            buffer_wait_match = re.search(r'\|(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z)\|.*?PartBufferManager: Waiting for buffer space \(Available slots before wait: (\d+)\)', line)
            if buffer_wait_match:
                timestamp_str = buffer_wait_match.group(1)
                timestamp = datetime.strptime(timestamp_str, '%Y-%m-%dT%H:%M:%S.%fZ')
                available = int(buffer_wait_match.group(2))
                
                data['buffer_capacity_events'].append({
                    'timestamp': timestamp,
                    'event': 'wait',
                    'available': available,
                    'total': None,  # Will be inferred from max seen
                    'in_use': None
                })
                
                if data['start_time'] is None or timestamp < data['start_time']:
                    data['start_time'] = timestamp
                if data['end_time'] is None or timestamp > data['end_time']:
                    data['end_time'] = timestamp
            
            # Format: PartBufferManager: Buffer space acquired (Available slots after acquire: X)
            buffer_acquired_match = re.search(r'\|(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z)\|.*?PartBufferManager: Buffer space acquired \(Available slots after acquire: (\d+)\)', line)
            if buffer_acquired_match:
                timestamp_str = buffer_acquired_match.group(1)
                timestamp = datetime.strptime(timestamp_str, '%Y-%m-%dT%H:%M:%S.%fZ')
                available = int(buffer_acquired_match.group(2))
                
                data['buffer_capacity_events'].append({
                    'timestamp': timestamp,
                    'event': 'acquired',
                    'available': available,
                    'total': None,
                    'in_use': None
                })
                
                if data['start_time'] is None or timestamp < data['start_time']:
                    data['start_time'] = timestamp
                if data['end_time'] is None or timestamp > data['end_time']:
                    data['end_time'] = timestamp
            
            # Format: PartBufferManager: Buffer space released (Available slots after release: X)
            buffer_released_match = re.search(r'\|(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z)\|.*?PartBufferManager: Buffer space released \(Available slots after release: (\d+)\)', line)
            if buffer_released_match:
                timestamp_str = buffer_released_match.group(1)
                timestamp = datetime.strptime(timestamp_str, '%Y-%m-%dT%H:%M:%S.%fZ')
                available = int(buffer_released_match.group(2))
                
                data['buffer_capacity_events'].append({
                    'timestamp': timestamp,
                    'event': 'released',
                    'available': available,
                    'total': None,
                    'in_use': None
                })
                
                if data['start_time'] is None or timestamp < data['start_time']:
                    data['start_time'] = timestamp
                if data['end_time'] is None or timestamp > data['end_time']:
                    data['end_time'] = timestamp
    
    # Infer total slots for buffer capacity events
    if data['buffer_capacity_events']:
        max_available = max(event['available'] for event in data['buffer_capacity_events'])
        for event in data['buffer_capacity_events']:
            event['total'] = max_available + 1  # Max seen + 1 to account for in-use
            event['in_use'] = event['total'] - event['available']
    
    # Calculate duration and throughput for each part by matching start/end times
    part_starts = {pc['part']: pc['timestamp'] for pc in data['part_completions'] if pc.get('type') == 'start'}
    
    for write in data['disk_writes']:
        part_num = write['part']
        if part_num in part_starts:
            start_time = part_starts[part_num]
            end_time = write['timestamp']
            duration = (end_time - start_time).total_seconds()
            
            # Calculate throughput (bytes to MB/s)
            if duration > 0:
                throughput_mbs = (write['bytes'] / (1024 * 1024)) / duration
            else:
                throughput_mbs = 0.0
            
            write['duration_s'] = duration
            write['throughput_mbs'] = throughput_mbs
        else:
            # No start time found - set defaults
            write['duration_s'] = 0.0
            write['throughput_mbs'] = 0.0
    
    # Report any disk writes that didn't get matched with part numbers
    unmatched_count = sum(1 for w in data['disk_writes'] if w['part'] is None)
    if unmatched_count > 0:
        print(f"\n⚠️  WARNING: {unmatched_count} disk write(s) found without matching part numbers!")
        print("These writes will be excluded from visualizations.\n")
        print("Unmatched disk writes:")
        for i, w in enumerate(data['disk_writes']):
            if w['part'] is None:
                print(f"  {i+1}. Timestamp: {w['timestamp']}, Offset: {w['offset']:,}, "
                      f"Size: {w['bytes']:,} bytes, Duration: {w['duration_s']:.2f}s")
        print("\nPossible causes:")
        print("  1. Log messages are out of order")
        print("  2. Part completion message is missing from logs")
        print("  3. Part completion message has different format")
        print("  4. Multiple disk writes between part completion messages")
        print()
    
    return data

def create_timeline_visualization(data, output_file='hanging_timeline.png'):
    """Create a detailed timeline showing when each part completed"""
    
    if not data['disk_writes']:
        print("No disk write data found")
        return
    
    fig = plt.figure(figsize=(20, 12))
    gs = GridSpec(3, 1, figure=fig, hspace=0.4, height_ratios=[2, 1, 1])
    
    # 1. Timeline with actual timestamps
    ax1 = fig.add_subplot(gs[0])
    
    # Sort by timestamp and filter out writes without part numbers
    writes = sorted(data['disk_writes'], key=lambda x: x['timestamp'])
    writes = [w for w in writes if w['part'] is not None]
    
    if not writes:
        print("No disk writes with part numbers found - cannot create timeline")
        return
    
    if data['start_time']:
        # Calculate relative time in seconds from start
        relative_times = [(w['timestamp'] - data['start_time']).total_seconds() for w in writes]
        parts = [w['part'] for w in writes]
        durations = [w['duration_s'] for w in writes]
        throughputs = [w['throughput_mbs'] for w in writes]
        
        # Calculate outliers (parts that took significantly longer)
        mean_duration = np.mean(durations)
        std_duration = np.std(durations)
        threshold = mean_duration + 1.5 * std_duration
        
        # Color code by performance
        colors = []
        for d, t in zip(durations, throughputs):
            if d > threshold:
                colors.append('#e74c3c')  # Red for hanging
            elif t < 0.07:
                colors.append('#f39c12')  # Orange for slow
            else:
                colors.append('#27ae60')  # Green for good
        
        # Create scatter plot with completion times
        scatter = ax1.scatter(relative_times, parts, c=colors, s=200, alpha=0.7, 
                             edgecolors='black', linewidths=2, zorder=3)
        
        # Add horizontal lines for each part
        for i, (time, part) in enumerate(zip(relative_times, parts)):
            ax1.plot([time - durations[i], time], [part, part], 
                    color=colors[i], linewidth=3, alpha=0.5, zorder=2)
        
        # Annotate outliers
        for i, (time, part, dur, tp) in enumerate(zip(relative_times, parts, durations, throughputs)):
            if dur > threshold:
                ax1.annotate(f'Part {part}\n{dur:.1f}s\n{tp:.2f} MB/s', 
                           xy=(time, part),
                           xytext=(10, 20), textcoords='offset points',
                           bbox=dict(boxstyle='round,pad=0.5', facecolor='red', alpha=0.7),
                           arrowprops=dict(arrowstyle='->', color='red', lw=2),
                           fontsize=9, fontweight='bold')
        
        ax1.set_xlabel('Time from Start (seconds)', fontsize=12, fontweight='bold')
        ax1.set_ylabel('Part Number', fontsize=12, fontweight='bold')
        ax1.set_title('Part Completion Timeline - HANGING PARTS HIGHLIGHTED IN RED', 
                     fontsize=14, fontweight='bold')
        ax1.grid(True, alpha=0.3, linestyle='--')
        
        # Add legend
        red_patch = mpatches.Patch(color='#e74c3c', label='Hanging (>1.5σ)')
        orange_patch = mpatches.Patch(color='#f39c12', label='Slow (<0.07 MB/s)')
        green_patch = mpatches.Patch(color='#27ae60', label='Normal')
        ax1.legend(handles=[red_patch, orange_patch, green_patch], loc='upper left', fontsize=11)
    
    # 2. Duration histogram with outliers highlighted
    ax2 = fig.add_subplot(gs[1])
    
    durations = [w['duration_s'] for w in writes]
    mean_duration = np.mean(durations)
    std_duration = np.std(durations)
    
    ax2.hist(durations, bins=30, color='#3498db', alpha=0.7, edgecolor='black')
    ax2.axvline(mean_duration, color='blue', linestyle='--', linewidth=2, 
               label=f'Mean: {mean_duration:.1f}s')
    ax2.axvline(mean_duration + 1.5 * std_duration, color='red', linestyle='--', linewidth=2,
               label=f'Threshold: {mean_duration + 1.5 * std_duration:.1f}s')
    
    # Highlight outliers
    outliers = [d for d in durations if d > mean_duration + 1.5 * std_duration]
    if outliers:
        ax2.hist(outliers, bins=30, color='red', alpha=0.8, edgecolor='black')
    
    ax2.set_xlabel('Duration (seconds)', fontsize=11, fontweight='bold')
    ax2.set_ylabel('Frequency', fontsize=11, fontweight='bold')
    ax2.set_title('Duration Distribution - Outliers in Red', fontsize=12, fontweight='bold')
    ax2.legend(fontsize=10)
    ax2.grid(True, alpha=0.3, axis='y')
    
    # 3. Throughput over time
    ax3 = fig.add_subplot(gs[2])
    
    if data['start_time']:
        relative_times = [(w['timestamp'] - data['start_time']).total_seconds() for w in writes]
        throughputs = [w['throughput_mbs'] for w in writes]
        
        ax3.plot(relative_times, throughputs, marker='o', linewidth=2, markersize=6, 
                color='#9b59b6', alpha=0.7)
        ax3.axhline(0.07, color='orange', linestyle='--', linewidth=2, 
                   label='0.07 MB/s threshold')
        ax3.fill_between(relative_times, 0, throughputs, alpha=0.3, color='#9b59b6')
        
        ax3.set_xlabel('Time from Start (seconds)', fontsize=11, fontweight='bold')
        ax3.set_ylabel('Throughput (MB/s)', fontsize=11, fontweight='bold')
        ax3.set_title('Throughput Over Time', fontsize=12, fontweight='bold')
        ax3.legend(fontsize=10)
        ax3.grid(True, alpha=0.3)
    
    plt.savefig(output_file, dpi=150, bbox_inches='tight')
    print(f"✓ Saved hanging timeline to: {output_file}")

def create_hanging_detection_report(data, output_file='hanging_report.png'):
    """Generate detailed report of hanging/slow parts"""
    
    if not data['disk_writes']:
        print("No data for hanging report")
        return
    
    fig = plt.figure(figsize=(18, 14))
    gs = GridSpec(4, 2, figure=fig, hspace=0.5, wspace=0.3)
    
    writes = sorted(data['disk_writes'], key=lambda x: x['timestamp'])
    writes = [w for w in writes if w['part'] is not None]
    durations = [w['duration_s'] for w in writes]
    parts = [w['part'] for w in writes]
    throughputs = [w['throughput_mbs'] for w in writes]
    
    mean_duration = np.mean(durations)
    std_duration = np.std(durations)
    threshold = mean_duration + 1.5 * std_duration
    
    # Identify problematic parts
    hanging_parts = []
    slow_parts = []
    
    for w in writes:
        if w['duration_s'] > threshold:
            hanging_parts.append(w)
        elif w['throughput_mbs'] < 0.07:
            slow_parts.append(w)
    
    # 1. Summary Text Report
    ax1 = fig.add_subplot(gs[0, :])
    ax1.axis('off')
    
    summary = f"""
╔══════════════════════════════════════════════════════════════════════════════════════╗
║                          HANGING PARTS DETECTION REPORT                              ║
╚══════════════════════════════════════════════════════════════════════════════════════╝

STATISTICS:
  Total Parts:              {len(writes)}
  Mean Duration:            {mean_duration:.2f}s
  Std Deviation:            {std_duration:.2f}s
  Hanging Threshold:        {threshold:.2f}s (Mean + 1.5σ)

PROBLEMATIC PARTS:
  Hanging Parts (>{threshold:.1f}s):  {len(hanging_parts)} parts
  Slow Parts (<0.07 MB/s):    {len(slow_parts)} parts

"""
    
    if hanging_parts:
        summary += "HANGING PARTS DETAILS:\n"
        for w in sorted(hanging_parts, key=lambda x: x['duration_s'], reverse=True):
            excess_time = w['duration_s'] - mean_duration
            summary += f"  • Part {w['part']:3d}: {w['duration_s']:6.1f}s ({excess_time:+5.1f}s over mean) - {w['throughput_mbs']:.3f} MB/s\n"
    
    if slow_parts:
        summary += "\nSLOW THROUGHPUT PARTS:\n"
        for w in sorted(slow_parts, key=lambda x: x['throughput_mbs']):
            if w not in hanging_parts:  # Don't duplicate
                summary += f"  • Part {w['part']:3d}: {w['throughput_mbs']:.3f} MB/s - {w['duration_s']:.1f}s\n"
    
    ax1.text(0.05, 0.95, summary, transform=ax1.transAxes, fontsize=10,
            verticalalignment='top', family='monospace',
            bbox=dict(boxstyle='round', facecolor='lightyellow', alpha=0.8))
    
    # 2. Part Duration Bar Chart (sorted by duration)
    ax2 = fig.add_subplot(gs[1, :])
    
    sorted_indices = np.argsort(durations)
    sorted_parts = [parts[i] for i in sorted_indices]
    sorted_durations = [durations[i] for i in sorted_indices]
    
    colors = ['#e74c3c' if d > threshold else '#27ae60' for d in sorted_durations]
    
    bars = ax2.bar(range(len(sorted_parts)), sorted_durations, color=colors, 
                   alpha=0.7, edgecolor='black')
    ax2.axhline(mean_duration, color='blue', linestyle='--', linewidth=2, 
               label=f'Mean: {mean_duration:.1f}s')
    ax2.axhline(threshold, color='red', linestyle='--', linewidth=2,
               label=f'Threshold: {threshold:.1f}s')
    
    # Label hanging parts
    for i, (part, dur) in enumerate(zip(sorted_parts, sorted_durations)):
        if dur > threshold:
            ax2.text(i, dur + 2, f'P{part}', ha='center', va='bottom', 
                    fontsize=8, fontweight='bold', color='red')
    
    ax2.set_xlabel('Parts (sorted by duration)', fontsize=11, fontweight='bold')
    ax2.set_ylabel('Duration (seconds)', fontsize=11, fontweight='bold')
    ax2.set_title('All Parts Sorted by Duration - Red = Hanging', fontsize=12, fontweight='bold')
    ax2.legend(fontsize=10)
    ax2.grid(True, alpha=0.3, axis='y')
    
    # 3. Throughput by Part
    ax3 = fig.add_subplot(gs[2, 0])
    
    part_throughput_map = {w['part']: w['throughput_mbs'] for w in writes}
    sorted_parts_by_num = sorted(part_throughput_map.keys())
    throughput_values = [part_throughput_map[p] for p in sorted_parts_by_num]
    
    colors_tp = ['#e74c3c' if t < 0.07 else '#27ae60' for t in throughput_values]
    
    ax3.bar(range(len(sorted_parts_by_num)), throughput_values, color=colors_tp, 
           alpha=0.7, edgecolor='black')
    ax3.axhline(0.07, color='orange', linestyle='--', linewidth=2, label='0.07 MB/s')
    ax3.set_xlabel('Part Number', fontsize=11, fontweight='bold')
    ax3.set_ylabel('Throughput (MB/s)', fontsize=11, fontweight='bold')
    ax3.set_title('Throughput by Part', fontsize=12, fontweight='bold')
    ax3.legend(fontsize=10)
    ax3.grid(True, alpha=0.3, axis='y')
    
    # 4. Duration vs Throughput Scatter
    ax4 = fig.add_subplot(gs[2, 1])
    
    colors_scatter = ['#e74c3c' if d > threshold else '#27ae60' for d in durations]
    ax4.scatter(throughputs, durations, c=colors_scatter, s=100, alpha=0.7, 
               edgecolors='black', linewidths=1.5)
    
    # Label hanging parts
    for w in writes:
        if w['duration_s'] > threshold:
            ax4.annotate(f"P{w['part']}", 
                        xy=(w['throughput_mbs'], w['duration_s']),
                        xytext=(5, 5), textcoords='offset points',
                        fontsize=8, fontweight='bold', color='red')
    
    ax4.axhline(threshold, color='red', linestyle='--', linewidth=2, alpha=0.5)
    ax4.axvline(0.07, color='orange', linestyle='--', linewidth=2, alpha=0.5)
    ax4.set_xlabel('Throughput (MB/s)', fontsize=11, fontweight='bold')
    ax4.set_ylabel('Duration (seconds)', fontsize=11, fontweight='bold')
    ax4.set_title('Duration vs Throughput', fontsize=12, fontweight='bold')
    ax4.grid(True, alpha=0.3)
    
    # 5. Completion Order Timeline
    ax5 = fig.add_subplot(gs[3, :])
    
    if data['start_time']:
        relative_times = [(w['timestamp'] - data['start_time']).total_seconds() for w in writes]
        
        # Create a sequential view
        for i, (time, part, dur) in enumerate(zip(relative_times, parts, durations)):
            color = '#e74c3c' if dur > threshold else '#27ae60'
            ax5.barh(i, dur, left=time - dur, height=0.8, color=color, 
                    alpha=0.7, edgecolor='black')
            
            # Label hanging parts
            if dur > threshold:
                ax5.text(time, i, f' P{part}', va='center', ha='left', 
                        fontsize=9, fontweight='bold', color='red')
        
        ax5.set_xlabel('Time from Start (seconds)', fontsize=11, fontweight='bold')
        ax5.set_ylabel('Completion Order', fontsize=11, fontweight='bold')
        ax5.set_title('Sequential Completion Timeline', fontsize=12, fontweight='bold')
        ax5.grid(True, alpha=0.3, axis='x')
    
    fig.suptitle('HANGING PARTS DETECTION REPORT', fontsize=16, fontweight='bold', 
                 color='#e74c3c')
    plt.savefig(output_file, dpi=150, bbox_inches='tight')
    print(f"✓ Saved hanging detection report to: {output_file}")

def create_gantt_chart(data, output_file='gantt_chart.png'):
    """Create a Gantt chart showing active download periods for each part"""
    
    if not data['disk_writes']:
        print("No data for Gantt chart")
        return
    
    writes = sorted(data['disk_writes'], key=lambda x: x['timestamp'])
    writes = [w for w in writes if w['part'] is not None]
    
    if not writes or not data['start_time']:
        print("Insufficient data for Gantt chart")
        return
    
    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(20, 12), 
                                    gridspec_kw={'height_ratios': [3, 1]})
    
    # Calculate start times for each part
    part_periods = []
    for w in writes:
        end_time = (w['timestamp'] - data['start_time']).total_seconds()
        start_time = end_time - w['duration_s']
        part_periods.append({
            'part': w['part'],
            'start': start_time,
            'end': end_time,
            'duration': w['duration_s'],
            'throughput': w['throughput_mbs']
        })
    
    # Sort by start time for better visualization
    part_periods_sorted = sorted(part_periods, key=lambda x: x['start'])
    
    # Detect hanging thresholds
    durations = [w['duration_s'] for w in writes]
    mean_duration = np.mean(durations)
    std_duration = np.std(durations)
    threshold = mean_duration + 1.5 * std_duration
    
    # Create Gantt chart
    colors_gantt = []
    for p in part_periods_sorted:
        if p['duration'] > threshold:
            colors_gantt.append('#e74c3c')  # Red for hanging
        elif p['throughput'] < 0.07:
            colors_gantt.append('#f39c12')  # Orange for slow
        else:
            colors_gantt.append('#27ae60')  # Green for normal
    
    # Plot bars
    for i, (period, color) in enumerate(zip(part_periods_sorted, colors_gantt)):
        ax1.barh(i, period['duration'], left=period['start'], height=0.8,
                color=color, alpha=0.7, edgecolor='black', linewidth=1.5)
        
        # Add part number label
        label_x = period['start'] + period['duration'] / 2
        ax1.text(label_x, i, f"P{period['part']}", 
                ha='center', va='center', fontsize=8, fontweight='bold')
    
    # Identify and highlight gaps (periods where nothing is downloading)
    gaps = []
    for i in range(len(part_periods_sorted) - 1):
        current_end = part_periods_sorted[i]['end']
        next_start = part_periods_sorted[i+1]['start']
        
        # Check if there's a gap (no overlap)
        if next_start > current_end:
            gap_duration = next_start - current_end
            if gap_duration > 1.0:  # Only show gaps > 1 second
                gaps.append({
                    'start': current_end,
                    'duration': gap_duration,
                    'position': i + 0.5
                })
                
                # Highlight the gap
                ax1.axvspan(current_end, next_start, alpha=0.3, color='red',
                           linestyle='--', linewidth=2)
                ax1.text(current_end + gap_duration/2, i + 0.5,
                        f'GAP: {gap_duration:.1f}s',
                        ha='center', va='center', fontsize=9,
                        bbox=dict(boxstyle='round,pad=0.5', facecolor='yellow', alpha=0.8),
                        fontweight='bold')
    
    ax1.set_xlabel('Time from Start (seconds)', fontsize=12, fontweight='bold')
    ax1.set_ylabel('Parts (ordered by start time)', fontsize=12, fontweight='bold')
    ax1.set_title('Gantt Chart: Active Download Periods - GAPS INDICATE HANGS', 
                 fontsize=14, fontweight='bold')
    ax1.grid(True, alpha=0.3, axis='x')
    ax1.set_yticks(range(len(part_periods_sorted)))
    ax1.set_yticklabels([f"P{p['part']}" for p in part_periods_sorted], fontsize=8)
    
    # Add legend
    red_patch = mpatches.Patch(color='#e74c3c', label='Hanging (>1.5σ)')
    orange_patch = mpatches.Patch(color='#f39c12', label='Slow (<0.07 MB/s)')
    green_patch = mpatches.Patch(color='#27ae60', label='Normal')
    gap_patch = mpatches.Patch(color='red', alpha=0.3, label='Idle Gap (>1s)')
    ax1.legend(handles=[red_patch, orange_patch, green_patch, gap_patch], 
              loc='upper right', fontsize=11)
    
    # Gap summary in second subplot
    ax2.axis('off')
    
    gap_summary = f"""
╔══════════════════════════════════════════════════════════════════╗
║                         GAP ANALYSIS SUMMARY                     ║
╚══════════════════════════════════════════════════════════════════╝

Total Gaps Detected (>1s): {len(gaps)}
"""
    
    if gaps:
        total_gap_time = sum(g['duration'] for g in gaps)
        total_download_time = part_periods_sorted[-1]['end'] - part_periods_sorted[0]['start']
        gap_percentage = (total_gap_time / total_download_time) * 100
        
        gap_summary += f"Total Idle Time: {total_gap_time:.1f}s ({gap_percentage:.1f}% of total time)\n"
        gap_summary += f"Average Gap Duration: {total_gap_time / len(gaps):.1f}s\n\n"
        gap_summary += "Largest Gaps:\n"
        
        sorted_gaps = sorted(gaps, key=lambda x: x['duration'], reverse=True)[:5]
        for g in sorted_gaps:
            gap_summary += f"  • {g['duration']:.1f}s gap at t={g['start']:.1f}s\n"
    else:
        gap_summary += "No significant gaps detected - good parallelism!\n"
    
    ax2.text(0.05, 0.95, gap_summary, transform=ax2.transAxes, fontsize=11,
            verticalalignment='top', family='monospace',
            bbox=dict(boxstyle='round', facecolor='lightyellow', alpha=0.8))
    
    plt.tight_layout()
    plt.savefig(output_file, dpi=150, bbox_inches='tight')
    print(f"✓ Saved Gantt chart to: {output_file}")

def create_concurrency_chart(data, output_file='concurrency_chart.png'):
    """Create a chart showing data processing concurrency (disk writes for FILE mode, consumer reads for STREAMING mode)
    
    This chart tracks how many parts are actively being processed by the application:
    - FILE MODE: Number of parts actively being written to disk
    - STREAMING MODE: Number of parts actively being consumed/read by application
    
    Note: This is DIFFERENT from HTTP download concurrency (see slot_tracking.png for HTTP concurrency).
    This chart helps identify if the bottleneck is in data processing (disk I/O or consumer speed)
    versus network downloads.
    """
    
    if not data['disk_writes'] or not data['start_time']:
        print("No data for concurrency chart")
        return
    
    writes = sorted(data['disk_writes'], key=lambda x: x['timestamp'])
    writes = [w for w in writes if w['part'] is not None]
    
    if not writes:
        print("No part data for concurrency chart")
        return
    
    mode = data.get('mode', 'unknown')
    
    # Calculate start and end times
    events = []
    for w in writes:
        end_time = (w['timestamp'] - data['start_time']).total_seconds()
        start_time = end_time - w['duration_s']
        events.append(('start', start_time, w['part']))
        events.append(('end', end_time, w['part']))
    
    # Sort events by time
    events.sort(key=lambda x: x[1])
    
    # Calculate concurrency level over time
    times = []
    concurrency_levels = []
    current_level = 0
    
    for event_type, time, part in events:
        times.append(time)
        if event_type == 'start':
            current_level += 1
        else:
            current_level -= 1
        concurrency_levels.append(current_level)
    
    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(18, 10))
    
    # Plot concurrency over time
    ax1.plot(times, concurrency_levels, linewidth=2.5, color='#3498db', 
            marker='o', markersize=4, alpha=0.7)
    ax1.fill_between(times, 0, concurrency_levels, alpha=0.3, color='#3498db')
    
    # Highlight zero concurrency (processing gaps)
    zero_periods = []
    in_zero_period = False
    zero_start = None
    
    for i, (time, level) in enumerate(zip(times, concurrency_levels)):
        if level == 0 and not in_zero_period:
            zero_start = time
            in_zero_period = True
        elif level > 0 and in_zero_period:
            zero_periods.append((zero_start, time))
            in_zero_period = False
    
    # Highlight zero concurrency periods
    for start, end in zero_periods:
        if end - start > 1.0:  # Only highlight gaps > 1s
            ax1.axvspan(start, end, alpha=0.3, color='red', linestyle='--')
            ax1.text((start + end) / 2, 0.5, f'GAP\n{end-start:.1f}s',
                    ha='center', va='center', fontsize=9,
                    bbox=dict(boxstyle='round,pad=0.3', facecolor='red', alpha=0.8),
                    color='white', fontweight='bold')
    
    # Mode-specific labels
    if mode == 'file':
        ylabel = 'Number of Parts Being Written to Disk'
        title = 'Data Processing Concurrency - FILE MODE: Disk Write Operations'
    elif mode == 'streaming':
        ylabel = 'Number of Parts Being Consumed by Application'
        title = 'Data Processing Concurrency - STREAMING MODE: Consumer Read Operations'
    else:
        ylabel = 'Number of Active Processing Operations'
        title = 'Data Processing Concurrency Over Time'
    
    ax1.set_xlabel('Time from Start (seconds)', fontsize=12, fontweight='bold')
    ax1.set_ylabel(ylabel, fontsize=12, fontweight='bold')
    ax1.set_title(title, fontsize=14, fontweight='bold')
    ax1.grid(True, alpha=0.3)
    ax1.set_ylim(bottom=-0.5)
    
    # Statistics subplot
    ax2.axis('off')
    
    max_concurrency = max(concurrency_levels)
    avg_concurrency = np.mean(concurrency_levels)
    
    # Calculate time at each concurrency level
    level_times = defaultdict(float)
    for i in range(len(times) - 1):
        duration = times[i + 1] - times[i]
        level_times[concurrency_levels[i]] += duration
    
    total_time = times[-1] - times[0]
    zero_time = level_times[0]
    zero_percentage = (zero_time / total_time) * 100 if total_time > 0 else 0
    
    # Mode-specific descriptions
    if mode == 'file':
        what_this_measures = "disk write operations"
        comparison_note = "Compare with slot_tracking.png to see HTTP download concurrency"
    elif mode == 'streaming':
        what_this_measures = "consumer read operations"
        comparison_note = "Compare with slot_tracking.png to see HTTP download concurrency"
    else:
        what_this_measures = "processing operations"
        comparison_note = "Compare with slot_tracking.png for HTTP concurrency"
    
    stats = f"""
╔════════════════════════════════════════════════════════════════════╗
║              DATA PROCESSING CONCURRENCY STATISTICS                ║
╚════════════════════════════════════════════════════════════════════╝

MODE: {mode.upper()}
Measuring: {what_this_measures}

Maximum Concurrency:     {max_concurrency} simultaneous operations
Average Concurrency:     {avg_concurrency:.2f} operations
Total Zero Periods:      {len([p for p in zero_periods if p[1]-p[0] > 1.0])} gaps
Time at Zero:            {zero_time:.1f}s ({zero_percentage:.1f}% of total)

Concurrency Level Distribution:
"""
    
    for level in sorted(level_times.keys()):
        time_at_level = level_times[level]
        percentage = (time_at_level / total_time) * 100
        bar = '█' * int(percentage / 2)
        stats += f"  {level} operations: {time_at_level:6.1f}s ({percentage:5.1f}%) {bar}\n"
    
    stats += f"\n💡 BOTTLENECK ANALYSIS:\n"
    stats += f"   {comparison_note}\n"
    stats += f"   \n"
    stats += f"   • If HTTP slots maxed but processing low → Consumer/disk bottleneck\n"
    stats += f"   • If processing high but HTTP not maxed → Network bottleneck\n"
    
    ax2.text(0.05, 0.95, stats, transform=ax2.transAxes, fontsize=10,
            verticalalignment='top', family='monospace',
            bbox=dict(boxstyle='round', facecolor='lightblue', alpha=0.8))
    
    plt.tight_layout()
    plt.savefig(output_file, dpi=150, bbox_inches='tight')
    print(f"✓ Saved concurrency chart to: {output_file}")

def create_gap_analysis_chart(data, output_file='gap_analysis.png'):
    """Analyze time gaps between when one part completes and the next starts"""
    
    if not data['disk_writes'] or not data['start_time']:
        print("No data for gap analysis")
        return
    
    writes = sorted(data['disk_writes'], key=lambda x: x['timestamp'])
    writes = [w for w in writes if w['part'] is not None]
    
    if len(writes) < 2:
        print("Need at least 2 parts for gap analysis")
        return
    
    # Calculate inter-part gaps
    gaps = []
    for i in range(len(writes) - 1):
        current_end = (writes[i]['timestamp'] - data['start_time']).total_seconds()
        next_start = current_end + (writes[i+1]['timestamp'] - writes[i]['timestamp']).total_seconds() - writes[i+1]['duration_s']
        
        gap = next_start - current_end
        gaps.append({
            'after_part': writes[i]['part'],
            'before_part': writes[i+1]['part'],
            'gap_seconds': gap,
            'time': current_end
        })
    
    fig, (ax1, ax2, ax3) = plt.subplots(3, 1, figsize=(18, 14))
    
    # 1. Gap timeline
    gap_times = [g['time'] for g in gaps]
    gap_values = [g['gap_seconds'] for g in gaps]
    
    colors = ['#e74c3c' if g > 5.0 else '#f39c12' if g > 1.0 else '#27ae60' 
              for g in gap_values]
    
    ax1.bar(range(len(gaps)), gap_values, color=colors, alpha=0.7, edgecolor='black')
    ax1.axhline(1.0, color='orange', linestyle='--', linewidth=2, label='1s threshold')
    ax1.axhline(5.0, color='red', linestyle='--', linewidth=2, label='5s threshold')
    
    # Label significant gaps
    for i, g in enumerate(gaps):
        if g['gap_seconds'] > 5.0:
            ax1.text(i, g['gap_seconds'] + 0.5, 
                    f"P{g['after_part']}→P{g['before_part']}\n{g['gap_seconds']:.1f}s",
                    ha='center', va='bottom', fontsize=8, fontweight='bold',
                    color='red')
    
    ax1.set_xlabel('Inter-Part Transition Number', fontsize=11, fontweight='bold')
    ax1.set_ylabel('Gap Duration (seconds)', fontsize=11, fontweight='bold')
    ax1.set_title('Inter-Part Gaps - Large Gaps Indicate Delays Between Parts', 
                 fontsize=13, fontweight='bold')
    ax1.legend(fontsize=10)
    ax1.grid(True, alpha=0.3, axis='y')
    
    # 2. Gap distribution histogram
    ax2.hist(gap_values, bins=30, color='#3498db', alpha=0.7, edgecolor='black')
    ax2.axvline(np.mean(gap_values), color='blue', linestyle='--', linewidth=2,
               label=f'Mean: {np.mean(gap_values):.2f}s')
    ax2.axvline(np.median(gap_values), color='green', linestyle='--', linewidth=2,
               label=f'Median: {np.median(gap_values):.2f}s')
    
    ax2.set_xlabel('Gap Duration (seconds)', fontsize=11, fontweight='bold')
    ax2.set_ylabel('Frequency', fontsize=11, fontweight='bold')
    ax2.set_title('Gap Duration Distribution', fontsize=12, fontweight='bold')
    ax2.legend(fontsize=10)
    ax2.grid(True, alpha=0.3, axis='y')
    
    # 3. Statistics
    ax3.axis('off')
    
    large_gaps = [g for g in gaps if g['gap_seconds'] > 5.0]
    medium_gaps = [g for g in gaps if 1.0 < g['gap_seconds'] <= 5.0]
    small_gaps = [g for g in gaps if g['gap_seconds'] <= 1.0]
    negative_gaps = [g for g in gaps if g['gap_seconds'] < 0]
    
    stats = f"""
╔═══════════════════════════════════════════════════════════════════════╗
║                       INTER-PART GAP ANALYSIS                         ║
╚═══════════════════════════════════════════════════════════════════════╝

Total Transitions: {len(gaps)}

Gap Categories:
  • Large gaps (>5s):    {len(large_gaps)} ({len(large_gaps)/len(gaps)*100:.1f}%)
  • Medium gaps (1-5s):  {len(medium_gaps)} ({len(medium_gaps)/len(gaps)*100:.1f}%)
  • Small gaps (<1s):    {len(small_gaps)} ({len(small_gaps)/len(gaps)*100:.1f}%)
  • Overlapping (< 0s):  {len(negative_gaps)} ({len(negative_gaps)/len(gaps)*100:.1f}%)

Statistics:
  Mean Gap:    {np.mean(gap_values):.3f}s
  Median Gap:  {np.median(gap_values):.3f}s
  Max Gap:     {max(gap_values):.3f}s
  Min Gap:     {min(gap_values):.3f}s
"""
    
    if large_gaps:
        stats += "\nLargest Gaps (>5s):\n"
        sorted_large = sorted(large_gaps, key=lambda x: x['gap_seconds'], reverse=True)[:5]
        for g in sorted_large:
            stats += f"  • Part {g['after_part']} → Part {g['before_part']}: {g['gap_seconds']:.1f}s at t={g['time']:.1f}s\n"
    
    if negative_gaps:
        stats += f"\nNote: {len(negative_gaps)} overlapping periods detected (good parallelism)\n"
    
    ax3.text(0.05, 0.95, stats, transform=ax3.transAxes, fontsize=10,
            verticalalignment='top', family='monospace',
            bbox=dict(boxstyle='round', facecolor='lightyellow', alpha=0.8))
    
    plt.tight_layout()
    plt.savefig(output_file, dpi=150, bbox_inches='tight')
    print(f"✓ Saved gap analysis to: {output_file}")

def create_combined_throughput_chart(data, output_file='combined_throughput.png'):
    """Show combined throughput across all active downloads at each moment"""
    
    if not data['disk_writes'] or not data['start_time']:
        print("No data for combined throughput chart")
        return
    
    writes = sorted(data['disk_writes'], key=lambda x: x['timestamp'])
    writes = [w for w in writes if w['part'] is not None]
    
    if not writes:
        print("No part data for combined throughput")
        return
    
    # Create time series with 0.1 second resolution
    end_time = (writes[-1]['timestamp'] - data['start_time']).total_seconds()
    time_points = np.arange(0, end_time + 0.1, 0.1)
    combined_throughput = np.zeros(len(time_points))
    
    # For each part, add its throughput during its active period
    for w in writes:
        part_end = (w['timestamp'] - data['start_time']).total_seconds()
        part_start = part_end - w['duration_s']
        
        # Find time points within this part's duration
        mask = (time_points >= part_start) & (time_points <= part_end)
        combined_throughput[mask] += w['throughput_mbs']
    
    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(18, 10))
    
    # Plot combined throughput
    ax1.plot(time_points, combined_throughput, linewidth=2, color='#8e44ad', alpha=0.8)
    ax1.fill_between(time_points, 0, combined_throughput, alpha=0.3, color='#8e44ad')
    
    # Identify and highlight zero throughput periods (hangs)
    zero_mask = combined_throughput == 0
    in_zero = False
    zero_start = None
    
    for i, (t, is_zero) in enumerate(zip(time_points, zero_mask)):
        if is_zero and not in_zero:
            zero_start = t
            in_zero = True
        elif not is_zero and in_zero:
            if t - zero_start > 1.0:  # Only highlight gaps > 1s
                ax1.axvspan(zero_start, t, alpha=0.3, color='red')
                ax1.text((zero_start + t) / 2, max(combined_throughput) * 0.1,
                        f'STALL\n{t-zero_start:.1f}s',
                        ha='center', va='center', fontsize=9,
                        bbox=dict(boxstyle='round,pad=0.3', facecolor='red', alpha=0.8),
                        color='white', fontweight='bold')
            in_zero = False
    
    ax1.set_xlabel('Time from Start (seconds)', fontsize=12, fontweight='bold')
    ax1.set_ylabel('Combined Throughput (MB/s)', fontsize=12, fontweight='bold')
    ax1.set_title('Total System Throughput Over Time - All Active Downloads Combined', 
                 fontsize=14, fontweight='bold')
    ax1.grid(True, alpha=0.3)
    
    # Statistics
    ax2.axis('off')
    
    max_throughput = np.max(combined_throughput)
    avg_throughput = np.mean(combined_throughput)
    avg_active_throughput = np.mean(combined_throughput[combined_throughput > 0])
    
    zero_time = np.sum(zero_mask) * 0.1
    total_time = len(time_points) * 0.1
    zero_percentage = (zero_time / total_time) * 100
    
    stats = f"""
╔══════════════════════════════════════════════════════════════════════╗
║                  COMBINED THROUGHPUT STATISTICS                      ║
╚══════════════════════════════════════════════════════════════════════╝

Maximum Combined Throughput:  {max_throughput:.2f} MB/s
Average Combined Throughput:  {avg_throughput:.2f} MB/s
Average When Active:          {avg_active_throughput:.2f} MB/s

System Idle Time:             {zero_time:.1f}s ({zero_percentage:.1f}% of total)
Active Download Time:         {total_time - zero_time:.1f}s ({100-zero_percentage:.1f}% of total)

Data Transferred:             {np.sum(combined_throughput) * 0.1:.2f} MB (approximate)
Effective Throughput:         {np.sum(combined_throughput) * 0.1 / total_time:.2f} MB/s

Analysis:
"""
    
    if zero_percentage > 20:
        stats += f"  ⚠️  WARNING: System idle {zero_percentage:.1f}% of the time!\n"
        stats += "     Significant hang/stall detected.\n"
    elif zero_percentage > 5:
        stats += f"  ⚠️  NOTICE: System idle {zero_percentage:.1f}% of the time.\n"
        stats += "     Some delays between parts.\n"
    else:
        stats += f"  ✓  Good utilization: Only {zero_percentage:.1f}% idle time.\n"
    
    if avg_active_throughput < 0.1:
        stats += "  ⚠️  WARNING: Low throughput when active (<0.1 MB/s)\n"
    
    ax2.text(0.05, 0.95, stats, transform=ax2.transAxes, fontsize=11,
            verticalalignment='top', family='monospace',
            bbox=dict(boxstyle='round', facecolor='lightcyan', alpha=0.8))
    
    plt.tight_layout()
    plt.savefig(output_file, dpi=150, bbox_inches='tight')
    print(f"✓ Saved combined throughput chart to: {output_file}")

def create_start_delay_chart(data, output_file='start_delay.png'):
    """Analyze how long each part waited before starting"""
    
    if not data['disk_writes'] or not data['start_time']:
        print("No data for start delay analysis")
        return
    
    writes = sorted(data['disk_writes'], key=lambda x: x['timestamp'])
    writes = [w for w in writes if w['part'] is not None]
    
    if len(writes) < 2:
        print("Need at least 2 parts for start delay analysis")
        return
    
    # Calculate start delays
    delays = []
    
    for i in range(len(writes)):
        part_end = (writes[i]['timestamp'] - data['start_time']).total_seconds()
        part_start = part_end - writes[i]['duration_s']
        
        if i == 0:
            delay = part_start  # Delay from overall start
        else:
            # Find the most recent completion before this part started
            prev_completions = [
                (writes[j]['timestamp'] - data['start_time']).total_seconds()
                for j in range(i)
            ]
            most_recent = max(prev_completions)
            delay = part_start - most_recent
        
        delays.append({
            'part': writes[i]['part'],
            'delay': delay,
            'start_time': part_start
        })
    
    fig, (ax1, ax2, ax3) = plt.subplots(3, 1, figsize=(18, 14))
    
    # 1. Start delay by part
    parts = [d['part'] for d in delays]
    delay_values = [d['delay'] for d in delays]
    
    colors = ['#e74c3c' if d > 5.0 else '#f39c12' if d > 1.0 else '#27ae60' 
              for d in delay_values]
    
    ax1.bar(range(len(delays)), delay_values, color=colors, alpha=0.7, edgecolor='black')
    ax1.axhline(0, color='black', linewidth=1)
    ax1.axhline(1.0, color='orange', linestyle='--', linewidth=2, label='1s delay')
    ax1.axhline(5.0, color='red', linestyle='--', linewidth=2, label='5s delay')
    
    # Label parts with significant delays
    for i, d in enumerate(delays):
        if d['delay'] > 5.0:
            ax1.text(i, d['delay'] + 0.5, f"P{d['part']}\n{d['delay']:.1f}s",
                    ha='center', va='bottom', fontsize=8, fontweight='bold', color='red')
    
    ax1.set_xlabel('Part Number (in completion order)', fontsize=11, fontweight='bold')
    ax1.set_ylabel('Start Delay (seconds)', fontsize=11, fontweight='bold')
    ax1.set_title('Time Delay Before Each Part Started Downloading', 
                 fontsize=13, fontweight='bold')
    ax1.legend(fontsize=10)
    ax1.grid(True, alpha=0.3, axis='y')
    ax1.set_xticks(range(len(delays)))
    ax1.set_xticklabels([f"P{d['part']}" for d in delays], rotation=45, fontsize=8)
    
    # 2. Start delay over time
    start_times = [d['start_time'] for d in delays]
    
    ax2.scatter(start_times, delay_values, c=colors, s=100, alpha=0.7, 
               edgecolors='black', linewidths=1.5)
    ax2.plot(start_times, delay_values, color='gray', linewidth=1, alpha=0.5, linestyle='--')
    
    ax2.axhline(0, color='black', linewidth=1)
    ax2.axhline(np.mean(delay_values), color='blue', linestyle='--', linewidth=2,
               label=f'Mean: {np.mean(delay_values):.2f}s')
    
    ax2.set_xlabel('Part Start Time (seconds from beginning)', fontsize=11, fontweight='bold')
    ax2.set_ylabel('Start Delay (seconds)', fontsize=11, fontweight='bold')
    ax2.set_title('Start Delays Over Time', fontsize=12, fontweight='bold')
    ax2.legend(fontsize=10)
    ax2.grid(True, alpha=0.3)
    
    # 3. Statistics
    ax3.axis('off')
    
    positive_delays = [d['delay'] for d in delays if d['delay'] > 0]
    negative_delays = [d['delay'] for d in delays if d['delay'] < 0]
    large_delays = [d for d in delays if d['delay'] > 5.0]
    
    stats = f"""
╔═══════════════════════════════════════════════════════════════════════╗
║                       START DELAY ANALYSIS                            ║
╚═══════════════════════════════════════════════════════════════════════╝

Total Parts: {len(delays)}

Delay Categories:
  • Large delays (>5s):   {len(large_delays)} ({len(large_delays)/len(delays)*100:.1f}%)
  • Positive delays:      {len(positive_delays)} ({len(positive_delays)/len(delays)*100:.1f}%)
  • Negative delays (<0): {len(negative_delays)} ({len(negative_delays)/len(delays)*100:.1f}%)

Statistics:
  Mean Delay:    {np.mean(delay_values):.3f}s
  Median Delay:  {np.median(delay_values):.3f}s
  Max Delay:     {max(delay_values):.3f}s
  Min Delay:     {min(delay_values):.3f}s
"""
    
    if large_delays:
        stats += "\nParts with Largest Start Delays (>5s):\n"
        sorted_large = sorted(large_delays, key=lambda x: x['delay'], reverse=True)[:5]
        for d in sorted_large:
            stats += f"  • Part {d['part']}: {d['delay']:.1f}s delay before starting\n"
    
    if negative_delays:
        stats += f"\nNote: {len(negative_delays)} parts started before previous parts completed (good parallelism)\n"
    
    ax3.text(0.05, 0.95, stats, transform=ax3.transAxes, fontsize=10,
            verticalalignment='top', family='monospace',
            bbox=dict(boxstyle='round', facecolor='lightyellow', alpha=0.8))
    
    plt.tight_layout()
    plt.savefig(output_file, dpi=150, bbox_inches='tight')
    print(f"✓ Saved start delay analysis to: {output_file}")

def create_performance_heatmap(data, output_file='performance_heatmap.png'):
    """Create a heatmap showing performance metrics for each part"""
    
    if not data['disk_writes']:
        print("No data for heatmap")
        return
    
    writes = sorted(data['disk_writes'], key=lambda x: x['part'] if x['part'] is not None else 999)
    writes = [w for w in writes if w['part'] is not None]
    
    if not writes:
        print("No part data available")
        return
    
    parts = [w['part'] for w in writes]
    durations = [w['duration_s'] for w in writes]
    throughputs = [w['throughput_mbs'] for w in writes]
    
    # Normalize metrics
    max_dur = max(durations)
    max_tp = max(throughputs)
    
    norm_durations = [d / max_dur for d in durations]
    norm_throughputs = [t / max_tp for t in throughputs]
    
    # Invert throughput (lower is worse)
    norm_throughputs_inv = [1 - t for t in norm_throughputs]
    
    fig, (ax1, ax2, ax3) = plt.subplots(3, 1, figsize=(16, 10))
    
    # 1. Duration Heatmap
    im1 = ax1.imshow([norm_durations], cmap='RdYlGn_r', aspect='auto', 
                     vmin=0, vmax=1, interpolation='nearest')
    ax1.set_yticks([0])
    ax1.set_yticklabels(['Duration'])
    ax1.set_xticks(range(len(parts)))
    ax1.set_xticklabels([f'P{p}' for p in parts], rotation=45)
    ax1.set_title('Duration Heatmap (Red = Slow)', fontsize=12, fontweight='bold')
    plt.colorbar(im1, ax=ax1, label='Normalized Duration')
    
    # 2. Throughput Heatmap
    im2 = ax2.imshow([norm_throughputs_inv], cmap='RdYlGn_r', aspect='auto',
                     vmin=0, vmax=1, interpolation='nearest')
    ax2.set_yticks([0])
    ax2.set_yticklabels(['Throughput'])
    ax2.set_xticks(range(len(parts)))
    ax2.set_xticklabels([f'P{p}' for p in parts], rotation=45)
    ax2.set_title('Throughput Heatmap (Red = Slow)', fontsize=12, fontweight='bold')
    plt.colorbar(im2, ax=ax2, label='Normalized Slowness')
    
    # 3. Combined Score
    combined = [(d + t) / 2 for d, t in zip(norm_durations, norm_throughputs_inv)]
    im3 = ax3.imshow([combined], cmap='RdYlGn_r', aspect='auto',
                     vmin=0, vmax=1, interpolation='nearest')
    ax3.set_yticks([0])
    ax3.set_yticklabels(['Combined'])
    ax3.set_xticks(range(len(parts)))
    ax3.set_xticklabels([f'P{p}' for p in parts], rotation=45)
    ax3.set_title('Combined Performance Score (Red = Worst)', fontsize=12, fontweight='bold')
    plt.colorbar(im3, ax=ax3, label='Performance Score')
    
    plt.tight_layout()
    plt.savefig(output_file, dpi=150, bbox_inches='tight')
    print(f"✓ Saved performance heatmap to: {output_file}")

def create_slot_tracking_chart(data, output_file='slot_tracking.png'):
    """Create charts showing HTTP slots and buffer capacity utilization over time"""
    
    if not data['http_slot_events'] and not data['buffer_capacity_events']:
        print("No slot tracking data found")
        return
    
    if not data['start_time']:
        print("No start time found for slot tracking")
        return
    
    fig = plt.figure(figsize=(20, 14))
    gs = GridSpec(3, 1, figure=fig, hspace=0.4, height_ratios=[1, 1, 1])
    
    # 1. HTTP Slots Over Time
    ax1 = fig.add_subplot(gs[0])
    
    if data['http_slot_events']:
        # Build timeline of HTTP slot usage
        http_events = sorted(data['http_slot_events'], key=lambda x: x['timestamp'])
        
        # Track slot usage over time by replaying events
        times = []
        slots_in_use = []
        current_in_use = 0
        total_slots = None
        
        for event in http_events:
            rel_time = (event['timestamp'] - data['start_time']).total_seconds()
            times.append(rel_time)
            
            if event['event'] == 'wait' and event['in_use'] is not None:
                current_in_use = event['in_use']
                if total_slots is None and event['total'] is not None:
                    total_slots = event['total']
            elif event['event'] == 'acquired':
                current_in_use += 1
            elif event['event'] == 'released' and event['in_use'] is not None:
                current_in_use = event['in_use']
                if total_slots is None and event['total'] is not None:
                    total_slots = event['total']
            
            slots_in_use.append(current_in_use)
        
        if times and total_slots:
            # Plot HTTP slots
            ax1.plot(times, slots_in_use, linewidth=2.5, color='#e74c3c', marker='o', 
                    markersize=3, alpha=0.8, label=f'HTTP Slots In Use (max={total_slots})')
            ax1.fill_between(times, 0, slots_in_use, alpha=0.3, color='#e74c3c')
            ax1.axhline(total_slots, color='red', linestyle='--', linewidth=2, 
                       label=f'Max HTTP Slots ({total_slots})')
            
            # Highlight when slots maxed out
            max_usage_periods = []
            in_max = False
            max_start = None
            
            for i, (t, usage) in enumerate(zip(times, slots_in_use)):
                if usage == total_slots and not in_max:
                    max_start = t
                    in_max = True
                elif usage < total_slots and in_max:
                    if t - max_start > 1.0:  # Only highlight if > 1s
                        max_usage_periods.append((max_start, t))
                    in_max = False
            
            for start, end in max_usage_periods:
                ax1.axvspan(start, end, alpha=0.2, color='orange')
                ax1.text((start + end) / 2, total_slots * 0.9, 
                        f'MAX\n{end-start:.1f}s',
                        ha='center', va='center', fontsize=8,
                        bbox=dict(boxstyle='round,pad=0.3', facecolor='orange', alpha=0.7),
                        fontweight='bold')
            
            ax1.set_xlabel('Time from Start (seconds)', fontsize=11, fontweight='bold')
            ax1.set_ylabel('HTTP Slots In Use', fontsize=11, fontweight='bold')
            ax1.set_title('HTTP Concurrency Slots Over Time - Orange = Maxed Out', 
                         fontsize=13, fontweight='bold')
            ax1.legend(fontsize=10)
            ax1.grid(True, alpha=0.3)
            ax1.set_ylim(bottom=-0.5, top=total_slots + 1)
    else:
        ax1.text(0.5, 0.5, 'No HTTP slot tracking data available', 
                ha='center', va='center', fontsize=14, transform=ax1.transAxes)
        ax1.axis('off')
    
    # 2. Buffer Capacity Over Time
    ax2 = fig.add_subplot(gs[1])
    
    if data['buffer_capacity_events']:
        # Build timeline of buffer capacity usage
        buffer_events = sorted(data['buffer_capacity_events'], key=lambda x: x['timestamp'])
        
        times = []
        slots_in_use = []
        current_in_use = 0
        total_slots = None
        
        for event in buffer_events:
            rel_time = (event['timestamp'] - data['start_time']).total_seconds()
            times.append(rel_time)
            
            if event['in_use'] is not None:
                current_in_use = event['in_use']
            
            if total_slots is None and event['total'] is not None:
                total_slots = event['total']
            
            # Track changes based on event type
            if event['event'] == 'acquired':
                current_in_use += 1
            elif event['event'] == 'released':
                current_in_use -= 1
                if current_in_use < 0:
                    current_in_use = 0
            
            slots_in_use.append(current_in_use)
        
        if times and total_slots:
            # Plot buffer capacity
            ax2.plot(times, slots_in_use, linewidth=2.5, color='#3498db', marker='o', 
                    markersize=3, alpha=0.8, label=f'Buffer Slots In Use (max={total_slots})')
            ax2.fill_between(times, 0, slots_in_use, alpha=0.3, color='#3498db')
            ax2.axhline(total_slots, color='blue', linestyle='--', linewidth=2, 
                       label=f'Max Buffer Slots ({total_slots})')
            
            # Highlight when buffer maxed out
            max_usage_periods = []
            in_max = False
            max_start = None
            
            for i, (t, usage) in enumerate(zip(times, slots_in_use)):
                if usage == total_slots and not in_max:
                    max_start = t
                    in_max = True
                elif usage < total_slots and in_max:
                    if t - max_start > 1.0:
                        max_usage_periods.append((max_start, t))
                    in_max = False
            
            for start, end in max_usage_periods:
                ax2.axvspan(start, end, alpha=0.2, color='orange')
                ax2.text((start + end) / 2, total_slots * 0.9,
                        f'FULL\n{end-start:.1f}s',
                        ha='center', va='center', fontsize=8,
                        bbox=dict(boxstyle='round,pad=0.3', facecolor='orange', alpha=0.7),
                        fontweight='bold')
            
            ax2.set_xlabel('Time from Start (seconds)', fontsize=11, fontweight='bold')
            ax2.set_ylabel('Buffer Slots In Use', fontsize=11, fontweight='bold')
            ax2.set_title('Buffer Capacity (MaxInMemoryParts) Over Time - Orange = Buffer Full', 
                         fontsize=13, fontweight='bold')
            ax2.legend(fontsize=10)
            ax2.grid(True, alpha=0.3)
            ax2.set_ylim(bottom=-0.5, top=total_slots + 1)
    else:
        ax2.text(0.5, 0.5, 'No buffer capacity tracking data available', 
                ha='center', va='center', fontsize=14, transform=ax2.transAxes)
        ax2.axis('off')
    
    # 3. Statistics Summary
    ax3 = fig.add_subplot(gs[2])
    ax3.axis('off')
    
    stats = "╔═══════════════════════════════════════════════════════════════════════╗\n"
    stats += "║                     SLOT TRACKING STATISTICS                         ║\n"
    stats += "╚═══════════════════════════════════════════════════════════════════════╝\n\n"
    
    if data['http_slot_events']:
        http_events = sorted(data['http_slot_events'], key=lambda x: x['timestamp'])
        total_http = next((e['total'] for e in http_events if e.get('total')), None)
        
        stats += f"HTTP SLOTS:\n"
        stats += f"  Total Available:     {total_http if total_http else 'N/A'}\n"
        stats += f"  Total Events:        {len(http_events)}\n"
        
        wait_events = [e for e in http_events if e['event'] == 'wait']
        acquired_events = [e for e in http_events if e['event'] == 'acquired']
        released_events = [e for e in http_events if e['event'] == 'released']
        
        stats += f"  Wait Events:         {len(wait_events)}\n"
        stats += f"  Acquired Events:     {len(acquired_events)}\n"
        stats += f"  Released Events:     {len(released_events)}\n"
        
        # Calculate max utilization
        max_in_use = max((e['in_use'] for e in http_events if e.get('in_use') is not None), default=0)
        if total_http:
            max_utilization = (max_in_use / total_http) * 100
            stats += f"  Peak Utilization:    {max_in_use}/{total_http} ({max_utilization:.1f}%)\n"
    
    if data['buffer_capacity_events']:
        buffer_events = sorted(data['buffer_capacity_events'], key=lambda x: x['timestamp'])
        total_buffer = next((e['total'] for e in buffer_events if e.get('total')), None)
        
        stats += f"\nBUFFER CAPACITY:\n"
        stats += f"  Total Available:     {total_buffer if total_buffer else 'N/A'}\n"
        stats += f"  Total Events:        {len(buffer_events)}\n"
        
        wait_events = [e for e in buffer_events if e['event'] == 'wait']
        acquired_events = [e for e in buffer_events if e['event'] == 'acquired']
        released_events = [e for e in buffer_events if e['event'] == 'released']
        
        stats += f"  Wait Events:         {len(wait_events)}\n"
        stats += f"  Acquired Events:     {len(acquired_events)}\n"
        stats += f"  Released Events:     {len(released_events)}\n"
        
        # Calculate max utilization
        max_in_use = max((e['in_use'] for e in buffer_events if e.get('in_use') is not None), default=0)
        if total_buffer:
            max_utilization = (max_in_use / total_buffer) * 100
            stats += f"  Peak Utilization:    {max_in_use}/{total_buffer} ({max_utilization:.1f}%)\n"
    
    stats += "\nANALYSIS:\n"
    
    # Analyze coordination between HTTP and buffer
    if data['http_slot_events'] and data['buffer_capacity_events']:
        stats += "  ✓ Both HTTP and buffer tracking available\n"
        stats += "    This allows analyzing coordination between\n"
        stats += "    download concurrency and memory buffering.\n"
    elif data['http_slot_events']:
        stats += "  ⚠️  Only HTTP slot tracking available\n"
        stats += "    Buffer capacity tracking not found in logs.\n"
    elif data['buffer_capacity_events']:
        stats += "  ⚠️  Only buffer capacity tracking available\n"
        stats += "    HTTP slot tracking not found in logs.\n"
    else:
        stats += "  ⚠️  No slot tracking data available\n"
    
    ax3.text(0.05, 0.95, stats, transform=ax3.transAxes, fontsize=10,
            verticalalignment='top', family='monospace',
            bbox=dict(boxstyle='round', facecolor='lightgreen', alpha=0.8))
    
    fig.suptitle('RESOURCE SLOT TRACKING - HTTP CONCURRENCY & BUFFER CAPACITY', 
                 fontsize=14, fontweight='bold', color='#2c3e50')
    
    plt.savefig(output_file, dpi=150, bbox_inches='tight')
    print(f"✓ Saved slot tracking chart to: {output_file}")

def print_console_summary(data):
    """Print a quick summary to console"""
    
    if not data['disk_writes']:
        print("No data to summarize")
        return
    
    writes = [w for w in data['disk_writes'] if w['part'] is not None]
    durations = [w['duration_s'] for w in writes]
    throughputs = [w['throughput_mbs'] for w in writes]
    
    mean_duration = np.mean(durations)
    std_duration = np.std(durations)
    threshold = mean_duration + 1.5 * std_duration
    
    hanging_parts = [w for w in writes if w['duration_s'] > threshold]
    slow_parts = [w for w in writes if w['throughput_mbs'] < 0.07]
    
    print("\n" + "="*70)
    print("QUICK SUMMARY - HANGING PARTS DETECTION")
    print("="*70)
    print(f"\nDownload Mode: {data.get('mode', 'unknown').upper()}")
    print(f"Total Parts Analyzed: {len(writes)}")
    print(f"Mean Duration: {mean_duration:.2f}s ± {std_duration:.2f}s")
    print(f"Hanging Threshold: {threshold:.2f}s")
    print(f"\nProblematic Parts Found:")
    print(f"  • Hanging (>{threshold:.1f}s): {len(hanging_parts)} parts")
    print(f"  • Slow (<0.07 MB/s):   {len(slow_parts)} parts")
    
    if hanging_parts:
        print(f"\n⚠️  HANGING PARTS DETECTED:")
        for w in sorted(hanging_parts, key=lambda x: x['duration_s'], reverse=True):
            excess = w['duration_s'] - mean_duration
            print(f"  Part {w['part']:3d}: {w['duration_s']:6.1f}s ({excess:+5.1f}s) @ {w['throughput_mbs']:.3f} MB/s")
    
    if data['start_time'] and data['end_time']:
        total_time = (data['end_time'] - data['start_time']).total_seconds()
        print(f"\nTotal Download Time: {total_time:.1f}s ({total_time/60:.1f} minutes)")
    
    # Mode-specific insights
    if data.get('mode') == 'streaming':
        print(f"\n💡 STREAMING MODE INSIGHTS:")
        print(f"   - Analysis based on BufferedMultipartStream operations")
        print(f"   - Throughput calculated from PartBufferManager read operations")
        print(f"   - No disk I/O involved - data streamed directly to memory")
    elif data.get('mode') == 'file':
        print(f"\n💡 FILE MODE INSIGHTS:")
        print(f"   - Analysis based on FilePartDataHandler operations")
        print(f"   - Throughput calculated from disk write operations")
        print(f"   - Data written to disk during download")
    
    print("="*70 + "\n")

def main():
    """Main execution"""
    if len(sys.argv) < 2:
        print("Usage: python analyze_multipart_hanging.py <logfile>")
        sys.exit(1)
    
    logfile = sys.argv[1]
    
    print(f"\n{'='*70}")
    print(f"MULTIPART DOWNLOAD - HANGING PARTS ANALYZER")
    print(f"{'='*70}\n")
    print(f"Analyzing: {logfile}\n")
    
    # Parse log
    print("Parsing log file...")
    data = parse_timestamps_and_parts(logfile)
    
    print(f"Found {len(data['disk_writes'])} disk write events")
    print(f"Found {len(data['part_completions'])} part completions")
    
    # Print console summary
    print_console_summary(data)
    
    # Generate visualizations
    print("Generating visualizations...")
    create_timeline_visualization(data)
    create_hanging_detection_report(data)
    create_performance_heatmap(data)
    
    # New visualizations for hang diagnosis
    print("Generating advanced hang diagnosis visualizations...")
    create_gantt_chart(data)
    create_concurrency_chart(data)
    create_gap_analysis_chart(data)
    create_combined_throughput_chart(data)
    create_start_delay_chart(data)
    
    # Slot tracking visualization
    print("Generating resource slot tracking visualization...")
    create_slot_tracking_chart(data)
    
    print(f"\n{'='*70}")
    print("ANALYSIS COMPLETE!")
    print(f"{'='*70}")
    print("\nGenerated files:")
    print("  Original Visualizations:")
    print("    1. hanging_timeline.png        - Timeline with hanging parts highlighted")
    print("    2. hanging_report.png          - Detailed hanging detection report")
    print("    3. performance_heatmap.png     - Performance heatmap by part")
    print("\n  New Hang Diagnosis Visualizations:")
    print("    4. gantt_chart.png             - Active download periods with gaps")
    print("    5. concurrency_chart.png       - Number of active downloads over time")
    print("    6. gap_analysis.png            - Time gaps between part completions")
    print("    7. combined_throughput.png     - Total system throughput over time")
    print("    8. start_delay.png             - Start delays for each part")
    print("    9. slot_tracking.png           - HTTP slots and buffer capacity over time")
    print()

if __name__ == '__main__':
    main()
