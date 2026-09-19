"""Deterministic, explainable diagnosis rules for incoming fault readings."""

from .models import SensorReading


def diagnose_fault(data):
    """Return fault type, severity, cause, and actions from one reading.

    The ESP32 may provide ``fault_type``. Measurements are still used to
    assign severity and the explanatory fields so every ingestion path gets
    the same diagnosis.
    """
    if not data.get('fault_status', False):
        return {
            'fault_type': '',
            'severity': '',
            'cause': '',
            'root_cause': '',
            'corrective_action': '',
        }

    voltages = [data.get(name, 0.0) or 0.0 for name in (
        'phase_r_voltage', 'phase_y_voltage', 'phase_b_voltage',
    )]
    currents = [data.get(name, 0.0) or 0.0 for name in (
        'phase_r_current', 'phase_y_current', 'phase_b_current',
    )]
    voltage_max = max(voltages)
    voltage_min = min(voltages)
    voltage_imbalance = (voltage_max - voltage_min) / voltage_max if voltage_max else 0.0
    max_current = max(currents)
    active_phases = sum(current >= 30.0 for current in currents)
    load = data.get('system_load', 0.0) or 0.0
    frequency = data.get('frequency', 50.0)
    reported_type = (data.get('fault_type') or '').strip().lower()

    # Prefer the three-phase measurement signature over a stale or generic
    # device label such as LG. Three active phase currents are an LLL fault;
    # the ingestion payload does not include neutral current to distinguish
    # LLL from LLLG, so an explicit LLLG label remains authoritative.
    if reported_type in {'lllg', 'three-phase-to-ground', 'three phase to ground'}:
        fault_type = 'LLLG'
    elif reported_type in {'lll', 'three-phase', 'three phase', 'r-y-b'} or active_phases == 3:
        fault_type = 'LLL'
    elif 'ground' in reported_type:
        fault_type = 'Line-to-ground'
    elif 'line-to-line' in reported_type or reported_type in {'ll', 'line to line'}:
        fault_type = 'Line-to-line'
    elif 'overload' in reported_type:
        fault_type = 'Overload'
    elif max_current >= 30 and load >= 85:
        fault_type = 'Overload'
    elif voltage_imbalance >= 0.20:
        fault_type = 'Line-to-ground'
    elif voltage_imbalance >= 0.08:
        fault_type = 'Line-to-line'
    else:
        fault_type = 'Electrical anomaly'

    if fault_type in {'LLL', 'LLLG'}:
        severity = SensorReading.SEVERITY_CRITICAL
        cause = 'Three-phase short circuit'
        root_cause = 'All three phase currents are elevated, consistent with an R-Y-B three-phase fault.'
        corrective_action = 'Trip and isolate the feeder, inspect all phase conductors and terminations, and verify phase separation before re-energizing.'
    elif fault_type == 'Line-to-ground':
        severity = SensorReading.SEVERITY_CRITICAL
        cause = 'Insulation breakdown or ground fault'
        root_cause = 'A phase voltage imbalance is consistent with insulation failure or an unintended path to ground.'
        corrective_action = 'Isolate the affected segment, inspect insulation and earthing, then test insulation resistance before re-energizing.'
    elif fault_type == 'Line-to-line':
        severity = SensorReading.SEVERITY_CRITICAL
        cause = 'Phase-to-phase short circuit'
        root_cause = 'The phase voltage imbalance is consistent with contact between two energized phases or damaged phase insulation.'
        corrective_action = 'Trip and isolate the feeder, inspect phase conductors and terminations, and verify phase separation before re-energizing.'
    elif fault_type == 'Overload':
        severity = SensorReading.SEVERITY_MAJOR
        cause = 'Sustained overload'
        root_cause = 'Measured current and system load indicate demand has exceeded the expected operating range for this feeder.'
        corrective_action = 'Rebalance load across adjacent feeders, inspect protection settings, and review demand before restoring full service.'
    else:
        severity = SensorReading.SEVERITY_MAJOR if (
            voltage_imbalance >= 0.08 or max_current >= 30 or load >= 85
            or frequency < 49.5 or frequency > 50.5
        ) else SensorReading.SEVERITY_MINOR
        cause = 'Abnormal electrical measurement'
        root_cause = 'The reading crossed a fault threshold without enough evidence to identify a specific fault mechanism.'
        corrective_action = 'Check the affected phases and repeat the measurement; inspect connections if the abnormal reading persists.'

    return {
        'fault_type': fault_type,
        'severity': severity,
        'cause': cause,
        'root_cause': root_cause,
        'corrective_action': corrective_action,
    }