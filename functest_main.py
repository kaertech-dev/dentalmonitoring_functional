import os
import re
import sys
import csv
import time
import json
import serial
import subprocess
import configparser
from datetime import datetime

from PyQt6 import uic
from PyQt6.QtWidgets import QApplication, QMainWindow, QMessageBox, QInputDialog, QLineEdit
from PyQt6.QtGui import QImage, QPixmap, QShortcut, QKeySequence, QStandardItemModel, QStandardItem
from PyQt6.QtCore import QTimer, Qt

from database import DatabaseConn, GoldenSample
from helper_classes import HTTPRequest, SettingsBox, StackedUI

# import logging
# logger = logging.getLogger(__name__)

Q_OK = QMessageBox.StandardButton.Ok
Q_YES = QMessageBox.StandardButton.Yes
Q_NO = QMessageBox.StandardButton.No

STATUS_DELAY = 800
LED_IND_DELAY = 100
READ_IMAGE_DELAY = 2000
UV_OFF_DELAY = 100

def get_path(raw_path):
    try:
        ret = os.path.join(sys._MEIPASS, raw_path)
    except AttributeError:
        ret = os.path.join('.', raw_path)
    return ret

from cryptography.fernet import Fernet
def decrypt(enc_message: str):
    enc_bytes = enc_message.encode()
    secret_key = b'wCzGXclj_DVpjx-2WzvTZI2i8chvybK82t-2eFkO8Ag='
    fernet = Fernet(secret_key)
    dec_bytes = fernet.decrypt(enc_bytes)
    return dec_bytes.decode()

class MainWindow(QMainWindow):
    def __init__(self, version):
        super().__init__()
        uic.loadUi(get_path('layout/functional_test.ui'), self)
        kaertech_logo = QImage(get_path(r"static/kaertech_logo.png")).scaled(90, 90, transformMode=Qt.TransformationMode.SmoothTransformation)
        self.logo_left.setPixmap(QPixmap.fromImage(kaertech_logo))
        dm_logo = QImage(get_path(r"static/dental_logo.png")).scaledToWidth(160, Qt.TransformationMode.SmoothTransformation)
        self.logo_right.setPixmap(QPixmap.fromImage(dm_logo))
        self.version.setText(version)

        self.config = {}
        self.csv_headers = ['serial_num', 'po_num', 'operator_en', 'shift', 'date_time', 'tester_code',
                            'bt_mac', 'ip_address', 'fw_version', 'batt_mv', 
                            'ui_red', 'ui_green', 'ui_blue', 'ui_orange', 
                            'df_lumi', 'df_snr', 'led_white',
                            'lf80_reso', 'lf80_contrast', 'lf80_r2g', 'lf80_b2g', 'lf80_snr', 'lf80_dotgrid',
                            'lf110_reso', 'lf110_contrast', 'lf110_r2g', 'lf110_b2g', 'lf110_snr', 'lf110_dotgrid',
                            'streaming', 'chrg_curr',
                            'duration', 'test_rep', 'status', 'fail_reason'
                            ]
        self.login_details = {'operator_en': '', 'shift': 'A'}
        self.load_config()
        self.load_limits()

        self.tableModel = QStandardItemModel()
        self.tableView.setModel(self.tableModel)
        self.init_test_variables()

        self.auto_abort_timer = QTimer()
        self.auto_abort_timer.setInterval(1000 * 40)
        self.auto_abort_timer.timeout.connect(self.internal_retry)
        self.bar_step = 100 / 28
        self.start_test_button.setEnabled(False)

        self.http_manager = HTTPRequest(self)
        self.stacker = StackedUI(self.test_limits, self.config)
        # self.stacker.fail_reason.connect(self.add_fail_reason)
        self.stacker.alt_signal.connect(self.alt_meas_end)
        self.stacker.led_okay.connect(self.led_catcher)

        # root_cmd = get_path('daq/BluetoothDevicePairing.exe')
        # self.unpair_cmd = [root_cmd, 'unpair-by-mac', '--mac', '', '--type', 'BluetoothLE']

        self.hw_timer = QTimer(self)
        self.hw_timer.timeout.connect(self.update_current)
        self.connect_port()

        self.wifi_timer = QTimer(self)
        self.wifi_timer.timeout.connect(self.stacker.wifi_widget.maintain_conn)
        self.wifi_timer.setInterval(5000)

        # Connect button click signal to slot
        self.start_test_button.clicked.connect(self.start_test)
        self.serialno_display.returnPressed.connect(self.validate_serial)
        self.serialno_display.textChanged.connect(self.reinit)
        self.settings_button.clicked.connect(self.open_settings)
        self.abort_button.clicked.connect(self.abort_signal)

    def reinit(self, new_text):
        if new_text == '':
            self.init_test_variables()
            self.start_test_button.setEnabled(False)
            self.abort_button.setEnabled(False)

    def internal_retry(self):
        print('=== RETRYING ===')
        res = QMessageBox.information(self, 'Warning', 'Test timed out. Retrying...', Q_OK)
        # self.unpair_cmd[3] = self.mac_address
        # resp_unpair = subprocess.run(self.unpair_cmd, stdout=subprocess.DEVNULL)
        self.stacker.unpair_bt()
        self.abort_signal()
        self.tableModel.clear()
        self.tableModel.setHorizontalHeaderLabels(['Test', 'Low', 'Value', 'High', 'Status', 'Fail Reason'])
        self.tableView.setColumnWidth(0, 140)
        self.tableView.setColumnWidth(1, 120)
        self.tableView.setColumnWidth(2, 120)
        self.tableView.setColumnWidth(3, 120)
        self.tableView.setColumnWidth(4, 73)
        self.tableView.setColumnWidth(5, 170)
        print('serial:', self.current_serial)
        print(self.head_details)
        print(self.tail_details)
        self.serialno_display.setText(self.current_serial)

        # self.led_results = {}
        self.cam_results = {}
        self.bringup_results = {}
        # self.all_results = {}
        self.fail_reasons = []

        self.auto_abort_timer.timeout.disconnect(self.internal_retry)
        self.auto_abort_timer.timeout.connect(lambda: self.add_fail_reason('TEST_TIMEOUT'))

        self.start_test_time = 0
        self.progress_percent = 0
        self.old_batt_lvl = 0
        self.start_test()
    
    def open_settings(self):
        mode_box = SettingsBox(self.oprtr_display.text(), self.shift_display.text())
        result = mode_box.exec()

        if result:
            self.oprtr_display.setText(mode_box.output['operator_en'])
            self.shift_display.setText(mode_box.output['shift'])
            if mode_box.output['mode'] == 'DEVELOPMENT':
                self.mode_label.setText('DEVELOPMENT')
                self.mode_label.setStyleSheet("background-color: rgb(170, 255, 255);")
            else:
                self.mode_label.setText('PRODUCTION')
                self.mode_label.setStyleSheet("background-color: rgb(255, 255, 0);")
            
            # self.load_config()
            self.init_test_variables()

    def connect_port(self):
        try:
            self.hw_serial = serial.Serial(port = self.config['hw_port'], baudrate = int(self.config['baud_rate']))
            self.hw_serial.reset_input_buffer()
            self.hw_serial.reset_output_buffer()
            # chrg_volt = int(self.config['charge_voltage']) / 1000
            # self.hw_serial.write(b'VSET2:4.20\r\n')
            self.messages.setText(f'POWER SUPPLY AT {self.config["hw_port"]}')
            self.enable_supply(False)
        except:
            self.hw_serial = None
            self.messages.setText('POWER SUPPLY NOT DETECTED')
            self.messages.setStyleSheet("color: rgb(220, 30, 30);")
            self.stacker.opcurr_display.setText("Not Detected")

    def update_current(self):
        if not self.hw_serial or not self.hw_serial.is_open:
            self.stacker.opcurr_display.setText("Disconnected")
            return

        current = self.read_current()
        if current is not None:
            self.stacker.opcurr_display.setText(f"{current:.3f} mA")
        else:
            self.stacker.opcurr_display.setText("No Reading")

    def read_current(self):
        if not self.hw_serial:
            return None
        try:
            self.hw_serial.reset_input_buffer()
            self.hw_serial.reset_output_buffer()
            self.hw_serial.write(b'IOUT2?\r\n')
            self.hw_serial.flush()
            response = self.hw_serial.readline().decode('ascii', errors='ignore').strip()
            if not response:
                response = self.hw_serial.read_until(expected=b'\n', size=100).decode('ascii', errors='ignore').strip()

            match = re.search(r'[-+]?\d*\.?\d+(?:[Ee][-+]?\d+)?', response)
            if not match:
                return None

            return float(match.group(0)) * 1000 # output in Amperes, convert to mA for limits
        except Exception:
            self.hw_serial.write(b'ERR?\r\n')
            self.hw_serial.flush()
            response = self.hw_serial.readline().decode('ascii', errors='ignore').strip()
            return None

    def enable_supply(self, state: bool):
        if not self.hw_serial:
            return None
        try:
            self.hw_serial.reset_input_buffer()
            self.hw_serial.reset_output_buffer()
            if state:
                self.hw_serial.write(b'OUT1\r\n')
            else:
                self.hw_serial.write(b'OUT0\r\n')
            self.hw_serial.flush()
            # response = self.hw_serial.readline().decode('ascii', errors='ignore').strip()
        except:
            pass

    def abort_signal(self):
        self.auto_abort_timer.stop()
        self.wifi_timer.stop()
        self.stacker.abort_test()
        self.http_manager.abortAll()

        if self.start_test_time:
            test_duration = time.time() - self.start_test_time
            self.duration_display.setText(f"{test_duration:.4f}")
            self.start_test_time = None
        self.enable_buttons(True)
        self.messages.setText('Enter serial number to start testing')
        self.serialno_display.setText("")
        self.serialno_display.setFocus()

    def enable_buttons(self, state: bool):
        if state == False:
            self.start_test_button.setEnabled(state)
        self.settings_button.setEnabled(state)

    def init_test_variables(self):
        self.current_serial = ''
        self.mac_address = ''
        self.head_details = {'serial_num': '', 'po_num': '', 'operator_en': '', 'shift': '', 'date_time': '', 'tester_code': ''}
        self.tail_details = {'duration': '', 'test_rep': '', 'status': ''}

        # self.led_results = {}
        self.cam_results = {}
        # self.stream_results = {}
        self.bringup_results = {}
        # self.all_results = {}
        self.fail_reasons = []

        self.start_test_time = 0
        self.progress_percent = 0
        self.old_batt_lvl = 0

        self.test_progress.reset()
        self.pass_fail_output.setText("")
        self.pass_fail_output.setStyleSheet("background-color: rgb(180, 180, 180);")
        # self.enable_buttons(True)

        self.tableModel.clear()
        self.tableModel.setHorizontalHeaderLabels(['Test', 'Low', 'Value', 'High', 'Status', 'Fail Reason'])
        self.tableView.setColumnWidth(0, 140)
        self.tableView.setColumnWidth(1, 120)
        self.tableView.setColumnWidth(2, 120)
        self.tableView.setColumnWidth(3, 120)
        self.tableView.setColumnWidth(4, 73)
        self.tableView.setColumnWidth(5, 170)

    # Add entry to table and final values
    def append_result(self, param_name: str, value, status: str, fail_reason = '', low: str = '', high: str = ''):
        test_item = QStandardItem(param_name.upper())
        low_item = QStandardItem(low)
        value_item = QStandardItem(str(value))
        high_item = QStandardItem(high)
        status_item = QStandardItem(status)
        fail_item = QStandardItem(fail_reason)
        self.tableModel.appendRow([test_item, low_item, value_item, high_item, status_item, fail_item])

        # if status == 'PASS':
        #     self.all_results[param_name] = 1
        # else:
        #     self.all_results[param_name] = 0
        #     self.fail_reasons.append(fail_reason)

        self.progress_percent += self.bar_step
        self.test_progress.setValue(round(self.progress_percent))

    # Add entry to table only (not in final values)
    def append_temp(self, param_name: str, value, status: str, fail_reason = '', low: str = '', high: str = ''):
        test_item = QStandardItem(param_name)
        low_item = QStandardItem(low)
        value_item = QStandardItem(str(value))
        high_item = QStandardItem(high)
        status_item = QStandardItem(status)
        fail_item = QStandardItem(fail_reason)
        self.tableModel.appendRow([test_item, low_item, value_item, high_item, status_item, fail_item])

    def add_fail_reason(self, fr_text: str, pop_up_txt: str = ''):
        self.fail_reasons.append(fr_text)
        QTimer.singleShot(10, self.auto_fail)
        self.activateWindow()
        if pop_up_txt == '':
            resp = QMessageBox.critical(self, 'Device FAIL', fr_text, Q_OK)
        else:
            resp = QMessageBox.critical(self, 'Device FAIL', pop_up_txt, Q_OK)

    def test_end(self):
        self.wifi_timer.stop()
        self.messages.setText('Enter serial number to start testing')
        self.enable_buttons(True)
        self.serialno_display.setText('')
        self.serialno_display.setFocus()
        # QTimer.singleShot(1000, lambda: self.serialno_display.textChanged.connect(self.reinit))
        # self.serialno_display.textChanged.connect(self.reinit)

    def upload_results(self):
        self.messages.setText('Uploading results...')
        self.write_csv()
        if self.mode_label.text() == 'PRODUCTION':
            try:
                if self.current_serial == self.golden_sample.serial():
                    self.golden_sample.log_test(self.tail_details['status'])
                else:
                    success, error_code = self.dbconn.db_insert(self.head_details, self.bringup_results, self.tail_details)
                    if not success:
                        QMessageBox.critical(self, 'Error', error_code, buttons=Q_OK)
                # ret = self.dbconn.get_db_status(self.current_serial)
            except Exception as e:
                # print('upload failed')
                QMessageBox.warning(self, 'Error', f'Database upload failed.\n{e}', Q_OK)

        QTimer.singleShot(1, self.test_end)

    def auto_fail(self):
        try:
            print('--- auto fail start')
            try:
                self.stacker.fail_reason.disconnect(self.add_fail_reason)
            except:
                pass

            self.auto_abort_timer.stop()
            self.activateWindow()
            self.raise_()
            self.test_progress.setValue(100)

            self.stacker.abort_test()

            # root_cmd = get_path('BluetoothDevicePairing.exe')
            # self.unpair_cmd = [root_cmd, 'unpair-by-mac', '--mac', self.mac_address, '--type', 'BluetoothLE']
            # self.unpair_cmd[3] = self.mac_address
            # resp_unpair = subprocess.run(self.unpair_cmd)
            self.stacker.unpair_bt()

            self.wifi_timer.stop()
            self.stacker.wifi_widget.forget_network()
            self.enable_supply(False)

            if self.config['use_lan'] or self.stacker.wifi_widget.restored:
                QTimer.singleShot(10, self.auto_fail_end)
            else:
                try:
                    self.stacker.wifi_widget.net_restored.disconnect()
                except TypeError:
                    pass
                self.stacker.wifi_widget.net_restored.connect(self.auto_fail_end)
        except Exception as e:
            QMessageBox.warning(self, 'Error', str(e), Q_OK)

    def auto_fail_end(self):
        try:
            print('--- auto fail end')
            try:
                self.stacker.wifi_widget.net_restored.disconnect(self.auto_fail_end)
            except TypeError:
                pass

            test_duration = time.time() - self.start_test_time
            self.duration_display.setText(f"{test_duration:.4f}")
            self.tail_details['duration'] = f"{test_duration:.2f}"
            # self.messages.setText('Test timeout.')
            print('FAIL', self.fail_reasons)
            self.tail_details['status'] = 0
            self.tail_details['fail_reason'] = ','.join(self.fail_reasons)[:1000]
            self.pass_fail_output.setText("FAIL")
            self.pass_fail_output.setStyleSheet("background-color: rgb(245, 0, 0);")

            self.stacker.wifi_widget.maintain_conn(True)
            QTimer.singleShot(500, self.upload_results)
        except Exception as e:
            QMessageBox.warning(self, 'Error', str(e), Q_OK)

    # End of functional test process
    def process_values(self):
        try:
            self.auto_abort_timer.stop()
            self.activateWindow()
            self.raise_()
            self.test_progress.setValue(100)
            try:
                self.stacker.wifi_widget.net_restored.disconnect(self.process_values)
            except TypeError:
                pass
            # QTimer.singleShot(1, self.shutdown_dut)

            test_duration = time.time() - self.start_test_time
            self.duration_display.setText(f"{test_duration:.4f}")
            self.tail_details['duration'] = f"{test_duration:.2f}"

            if len(self.fail_reasons) == 0:
                self.tail_details['status'] = 1
                self.pass_fail_output.setText("PASS")
                self.pass_fail_output.setStyleSheet("background-color: rgb(20, 230, 20);")
            else:
                self.tail_details['status'] = 0
                self.tail_details['fail_reason'] = ','.join(self.fail_reasons)[:1000]
                self.pass_fail_output.setText("FAIL")
                self.pass_fail_output.setStyleSheet("background-color: rgb(245, 0, 0);")

            self.stacker.wifi_widget.maintain_conn(True)
            QTimer.singleShot(500, self.upload_results)
        except Exception as e:
            QMessageBox.warning(self, 'Processing', str(e), Q_OK)
            self.abort_signal()

    def shutdown_dut(self):
        print('shutting down...')
        self.http_manager.post('shutdown', f'http://{self.device_ip}/shutdown')
        ret, resp = self.http_manager.read_response('shutdown')
        # print(ret, resp)
        QTimer.singleShot(1, self.stacker.wifi_widget.forget_network)

    def charging_status(self):
        try:
            self.auto_abort_timer.start()
            # print('step 8 end')
            curr_meas = self.read_current()
            self.hw_timer.stop()

            if curr_meas or self.oprtr_display.text() == 'D3BUG':
                self.append_result('chrg_current', curr_meas, 'PASS')
            else:
                self.append_result('chrg_current', -1, 'FAIL', 'CHARGE_FAIL')
                res = QMessageBox.critical(self.stacker, 'Device FAIL', 'Charging failed', Q_OK)

            self.shutdown_dut()
            self.bringup_results['chrg_curr'] = curr_meas
            self.enable_supply(False)

            if self.config['use_lan'] or self.stacker.wifi_widget.restored:
                QTimer.singleShot(1, self.process_values)
            else:
                self.stacker.wifi_widget.net_restored.connect(self.process_values)
        except Exception as e:
            QMessageBox.warning(self, 'Charging End', str(e), Q_OK)
            self.abort_signal()

    # Step 8. Charging Test
    def charging_test(self):
        try:
            self.wifi_timer.stop()
            self.messages.setText('Charging device...')
            self.auto_abort_timer.start()
            # print('Step 8 start')
            self.enable_supply(True)
            try:
                self.stacker.done_stream.disconnect(self.close_stream)
            except TypeError:
                pass
            self.stacker.s6_chrg.setChecked(True)

            if self.hw_serial:
                self.hw_timer.start(1000)
            
            QTimer.singleShot(5000, self.charging_status)
        except Exception as e:
            QMessageBox.warning(self, 'Charging Start', str(e), Q_OK)
            self.abort_signal()

    # Step 7 end
    def close_stream(self):
        try:
            self.auto_abort_timer.start()
            try:
                self.stacker.fail_reason.disconnect(self.add_fail_reason)
            except:
                pass
            
            if 'STREAM_FAIL' not in self.fail_reasons:
                self.bringup_results['streaming'] = 1
                self.append_result('stream', '-', 'PASS')
            
            self.http_manager.put('white', 
                                f'http://{self.device_ip}/torch-mode', 
                                'text/plain', 
                                'off', 
                                self.charging_test,
                                100)
        except Exception as e:
            QMessageBox.warning(self, 'Close Stream', str(e), Q_OK)
            self.abort_signal()

    def check_stream(self):
        status, content = self.http_manager.read_response('stream')
        if status != 200:
            QTimer.singleShot(1000, self.auto_fail)
            self.append_result('Stream', '', 'FAIL', 'STREAM_FAIL')
            res = QMessageBox.critical(self.stacker, 'API Fail', f'Stream Failed: {status}', Q_YES)
            self.add_fail_reason('STREAM_FAIL')

    # Step 7. Streaming & Connectivity Test
    def get_stream(self):
        self.messages.setText('Starting stream...')
        self.auto_abort_timer.start()

        try:
            # self.http_manager.get('stream', f'http://{self.device_ip}/preview-stream?camera=center', self.check_stream)
            stream_link = f'http://{self.device_ip}/preview-stream?camera=center'
            self.stacker.fail_reason.connect(self.add_fail_reason)
            self.stacker.onTop()
            self.stacker.stream_start(stream_link)

        except Exception as e:
            resp = QMessageBox.critical(self, 'Start Stream', str(e), Q_YES)
            self.append_result('stream', '-', 'FAIL', 'STREAM_FAIL')
            # QTimer.singleShot(10, self.auto_fail)
            self.add_fail_reason('STREAM_FAIL')

    # Step 4 end
    def torch_enabled(self):
        try:
            self.auto_abort_timer.stop()
            ret, content = self.http_manager.read_response('white')
            print('-- torch on', ret)
            
            res = QMessageBox.question(self.stacker, 'Info', 'Are the white LEDs turned on?', buttons=Q_YES | Q_NO)
            if res == Q_YES:
                # self.stacker.wifi_widget.maintain_conn()
                self.append_result('led_white', '-', 'PASS')
                self.lit80_retry = 6
                self.current_mode = 'lit_80'
                self.http_manager.post('lit_80_frame', 
                                    f'http://{self.device_ip}/take-pictures', 
                                    self.read_image_id,
                                    READ_IMAGE_DELAY)
            else:
                self.append_result('led_white', '-', 'FAIL', 'LED_FAIL')
                # QTimer.singleShot(10, self.auto_fail)
                self.add_fail_reason('LED_FAIL')
                return
        except Exception as e:
            QMessageBox.warning(self, 'Torch Off', str(e), Q_OK)
            self.abort_signal()

    # Step 4: White LED Test
    def torch_test(self):
        try:
            self.auto_abort_timer.start()
            # print('--- TORCH ON')
            self.messages.setText('Turning on Torch LEDs...')
            # increased delay to allow LEDs to turn on
            # self.stacker.wifi_widget.maintain_conn()
            self.http_manager.put('white', 
                                f'http://{self.device_ip}/torch-mode', 
                                'text/plain', 
                                'white')
            # self.http_manager.put('fluorescent', f'http://{self.device_ip}/torch-mode', 'text/plain', 'fluorescent')
            QTimer.singleShot(1000, self.torch_enabled)
        except Exception as e:
            QMessageBox.warning(self, 'Torch On', str(e), Q_OK)
            self.abort_signal()

    def led_catcher(self, lumi_val):
        self.bringup_results['led_white'] = round(lumi_val, 3)
        df_lumi = self.bringup_results.get('df_lumi', 0)
        print('df lumi', df_lumi)
        print('lf80 lumi', lumi_val)
        self.append_temp('led_white', round(lumi_val, 3), '-')
        # change to Not Temp when limits are finalized
        # if lumi_val > float(self.test_limits['led_luminance']['minimum']):
        #     self.append_result('led_white', lumi_val, 'PASS')
        # else:
        #     self.append_result('led_white', lumi_val, 'FAIL', 'LED_FAIL')

    # Routes step 3 to 4, and step 5 to 6
    def next_step(self):
        try:
            self.auto_abort_timer.start()
            # print(self.cam_results)
            if len(self.cam_results['lit_80']) < len(self.cam_list):
                # if DF bad = camera issue
                # DF test done, go to LF test
                QTimer.singleShot(1, self.torch_test)
            elif len(self.cam_results['lit_110']) < len(self.cam_list):
                # self.stacker.wifi_widget.maintain_conn()
                self.auto_abort_timer.stop()
                res = QMessageBox.information(self.stacker, 'IMPORTANT', 'Lift the DUT cradle to 110mm position then click OK', Q_OK)
                self.lit110_retry = 6
                self.current_mode = 'lit_110'
                self.http_manager.post('lit_110_frame', 
                                            f'http://{self.device_ip}/take-pictures', 
                                            self.read_image_id,
                                            READ_IMAGE_DELAY)
            else:
                # if DF good, LF bad = LED issue
                # LF test done, go to S3 calibration
                
                for name in self.cam_list.keys():
                    dark_ft = self.cam_results['dark'].get(name)
                    lit_80_ft = self.cam_results['lit_80'].get(name)
                    lit_110_ft = self.cam_results['lit_110'].get(name)
                    total = dark_ft + lit_80_ft + lit_110_ft

                    if total == 3:
                        self.append_result(f"{name}_cam", 1, 'PASS')
                    else:
                        self.append_result(f"{name}_cam", 0, 'FAIL', 'CAM_FAIL')
                        # QTimer.singleShot(10, self.auto_fail)
                        self.add_fail_reason('CAM_FAIL')
                        return
                try:
                    self.stacker.done_measure.disconnect(self.ft_measure_end)
                except TypeError:
                    pass
                QTimer.singleShot(1, self.get_stream)
        except Exception as e:
            QMessageBox.warning(self, 'Error', str(e), Q_OK)
            self.abort_signal()

    def alt_meas_end(self, dict_values):
        print('-- incoming', dict_values)
        self.bringup_results = self.bringup_results | dict_values
        for key, values in dict_values.items():
            if 'lf80' in key:
                alt_key = self.test_limits["lit_frame_80mm"]
            elif 'lf110' in key:
                alt_key = self.test_limits["lit_frame_110mm"]
            else:
                alt_key = self.test_limits["dark_frame_test"]

            param = key.split('_')[1]
            param_limit = alt_key[param]
            low = str(param_limit.get('minimum', ''))
            high = str(param_limit.get('maximum', ''))
            self.append_result(key, values, 'PASS', low=low, high=high)

    # Step 3.3/5.3: Receive test values
    def ft_measure_end(self, cam_name, mode, status):
        try:
            self.auto_abort_timer.start()
            t_name = f'{cam_name}_cam_{mode}'
            # print(f"--- RESULTS: {cam_name} {mode} {status}")
            if status == 1:
                self.cam_results[mode].update({cam_name: 1})
                self.append_temp(t_name, '-', 'PASS')
            else:
                self.cam_results[mode].update({cam_name: 0})
                self.append_temp(t_name, '-', 'FAIL', 'CAM_FAIL')
                # QTimer.singleShot(10, self.auto_fail)
                self.add_fail_reason('CAM_FAIL', 'Parameter/s did not pass limits')
                return

            if len(self.cam_results[mode]) < len(self.cam_list):
                next_list = [i for i in self.cam_list.keys() if i not in self.cam_results[mode].keys()]
                QTimer.singleShot(1, lambda: self.start_measure(next_list[0], mode))
            else:
                QTimer.singleShot(1, self.next_step)
        except Exception as e:
            QMessageBox.warning(self, f'Image Results - {self.current_mode}', str(e), Q_OK)
            self.abort_signal()

    # Step 3.2/5.2: Measure dark/lit frame parameters
    def start_measure(self, cam_name, mode):
        try:
            self.auto_abort_timer.start()
            id = self.cam_list[cam_name]
            status, content = self.http_manager.read_response(id)
            print('-- meas', mode, status)
            # print(content[:100])
            self.stacker.onTop()
            # print(f"--- MEASURE: {cam_name} {mode}")
            self.messages.setText('Measuring image parameters...')
            if status == 200:
                if mode == 'dark':
                    self.stacker.dft_start(self.current_serial, cam_name, content)
                elif mode == 'lit_80':
                    self.stacker.lft_start(self.current_serial, cam_name, 80, content)
                elif mode == 'lit_110':
                    self.stacker.lft_start(self.current_serial, cam_name, 110, content)
            else:
                if status == 404:
                    err_text = "Photo Not Found"
                elif status == 500:
                    err_text = "Device Internal Error"
                elif status is None:
                    err_text = "Connection Error"
                else:
                    err_text = ""
                # res = QMessageBox.critical(self.stacker, 'API Fail', f'Get Photo Failed: {status}{err_text}', Q_YES)
                self.cam_results[mode].update({cam_name: 0})
                self.append_temp(f'{cam_name}_cam_{mode}', '-', 'FAIL', 'CAM_FAIL')
                # self.fail_reasons.append(f'API_FAIL {status}')
                self.add_fail_reason(f'GET_IMG {err_text}', f'Get Photo Failed: {status}\n{err_text}')
                return
        except Exception as e:
            QMessageBox.warning(self, f'Measure - {self.current_mode}', str(e), Q_OK)
            self.abort_signal()

    # Step 3.1/5.1: Trigger dark/lit frame capture
    def read_image_id(self):
        try:
            self.auto_abort_timer.start()
            status, content = self.http_manager.read_response(self.current_mode + '_frame')
            # print(self.current_mode, 'image ids:', content)
            print('-- read', self.current_mode, status)
            self.messages.setText('Retrieving image...')

            if status == 201:
                self.cam_list = json.loads(str(content, 'utf-8')) # = {'center': id, 'left': id, 'right': id}
                id = self.cam_list.get('center')
                self.http_manager.get(id, 
                                    f'http://{self.device_ip}/photo/{id}', 
                                    lambda: self.start_measure('center', self.current_mode))
                return
            
            if self.current_mode == 'dark' and self.dark_test_retry > 0:
                self.dark_test_retry -= 1
                # print('dark', self.dark_test_retry)
                self.http_manager.post('dark_frame', 
                                        f'http://{self.device_ip}/take-pictures', 
                                        self.read_image_id,
                                        READ_IMAGE_DELAY)
            elif self.current_mode == 'lit_80' and self.lit80_retry > 0:
                self.lit80_retry -= 1
                # print('lit80', self.lit80_retry)
                self.current_mode = 'lit_80'
                self.http_manager.post('lit_80_frame', 
                                    f'http://{self.device_ip}/take-pictures', 
                                    self.read_image_id,
                                    READ_IMAGE_DELAY)
            elif self.current_mode == 'lit_110' and self.lit110_retry > 0:
                self.lit110_retry -= 1
                # print('lit110', self.lit110_retry)
                self.current_mode = 'lit_110'
                self.http_manager.post('lit_110_frame', 
                                            f'http://{self.device_ip}/take-pictures', 
                                            self.read_image_id,
                                            READ_IMAGE_DELAY)
            else:
                if status == 500:
                    err_text = "Camera Not Detected"
                elif status == 429:
                    err_text = "Storage Full"
                elif status is None:
                    err_text = "Connection Error"
                else:
                    err_text = ""
                # res = QMessageBox.critical(self, 'API Fail', f'Take Picture Failed: {status}{err_text}', Q_YES)
                # QTimer.singleShot(10, self.process_values)
                self.add_fail_reason(f'CAP_ERR {err_text}', f'Take Picture Failed: {status}\n{err_text}')
                return
        except Exception as e:
            QMessageBox.warning(self, f'Read Image - {self.current_mode}', str(e), Q_OK)
            self.abort_signal()

    # Step 2 loopback/end
    def off_led_status(self):
        try:
            self.auto_abort_timer.start()
            id = self.ui_colors[self.curr_color]
            ret, response = self.http_manager.read_response(id)
            print('-- led off', id, ret)
            
            self.curr_color += 1
            if self.curr_color < len(self.ui_colors):
                QTimer.singleShot(1, self.get_led_status)
            else:
                # print(self.ui_results)
                # ret, response = self.http_manager.read_response('default')
                # print('-- led put', id, ret)
                self.dark_test_retry = 6
                self.current_mode = 'dark'
                self.cam_results = {'dark': {}, 'lit_80': {}, 'lit_110': {}}
                self.http_manager.post('dark_frame', 
                                    f'http://{self.device_ip}/take-pictures', 
                                    self.read_image_id,
                                    READ_IMAGE_DELAY)
        except Exception as e:
            QMessageBox.warning(self, 'Indicator LED', str(e), Q_OK)
            self.abort_signal()

    def off_request(self):
        try:
            id = self.ui_colors[self.curr_color]
            ui_led_ctrl = {"color": id, "on": False}
            self.http_manager.put(id, 
                                f'http://{self.device_ip}/status-led', 
                                'application/json', 
                                json.dumps(ui_led_ctrl), 
                                self.off_led_status,
                                LED_IND_DELAY)
        except Exception as e:
            QMessageBox.warning(self, 'Indicator LED - Off', str(e), Q_OK)
            self.abort_signal()

    # Step 2 loop: turn off LED
    def read_led_status(self):
        try:
            self.auto_abort_timer.start()
            id = self.ui_colors[self.curr_color]
            ret, response = self.http_manager.read_response(id)
            print('-- led on', id, ret)

            if ret == 200:
                ind_result = self.stacker.add_ind_led(id)
                ind_status = ind_result.get('status')
                rgb_values = ind_result.get('value')
                limits = ind_result.get('limits')
                # print(id, ind_status, self.led_retry)
                if ind_status:
                    self.ui_results[id] = ind_status
                    self.bringup_results[f"ui_{id}"] = rgb_values
                    self.append_result(f'ui_{id}', rgb_values, 'PASS', low=limits)
                    QTimer.singleShot(1000, self.off_request)
                    return
            
            if self.led_retry:
                self.__reset_leds()
                self.led_retry -= 1
                ui_led_ctrl = {"color": self.ui_colors[self.curr_color], "on": True}
                self.http_manager.put(self.ui_colors[self.curr_color], 
                                    f'http://{self.device_ip}/status-led', 
                                    'application/json', 
                                    json.dumps(ui_led_ctrl), 
                                    self.read_led_status,
                                    LED_IND_DELAY)
            else:
                self.ui_results[id] = ind_status
                self.bringup_results[f"ui_{id}"] = rgb_values
                self.append_result(f'ui_{id}', rgb_values, 'FAIL', 'LED_IND_FAIL', low=limits)
                # QTimer.singleShot(10, self.auto_fail)
                self.add_fail_reason('LED_IND_FAIL', f'Indicator fail: {id}')
                return
        except Exception as e:
            QMessageBox.warning(self, 'Indicator LED - Read', str(e), Q_OK)
            self.abort_signal()

    # Step 2 loop: turn on LED
    def get_led_status(self):
        try:
            self.auto_abort_timer.start()
            self.led_retry = 6
            self.messages.setText(f'Testing indicator LEDs: {self.ui_colors[self.curr_color].upper()}')
            ui_led_ctrl = {"color": self.ui_colors[self.curr_color], "on": True}
            self.http_manager.put(self.ui_colors[self.curr_color], 
                                f'http://{self.device_ip}/status-led', 
                                'application/json', 
                                json.dumps(ui_led_ctrl), 
                                self.read_led_status,
                                LED_IND_DELAY)
        except Exception as e:
            QMessageBox.warning(self, 'Indicator LED - Get', str(e), Q_OK)
            self.abort_signal()

    def __reset_leds(self):
        for col in self.ui_colors:
            ui_led_ctrl = {"color": col, "on": False}
            self.http_manager.put('default', 
                                f'http://{self.device_ip}/status-led', 
                                'application/json', 
                                json.dumps(ui_led_ctrl))

    # Step 2: Indicator LED Test
    def indicator_led_test(self):
        try:
            self.auto_abort_timer.start()
            self.ui_colors = ['red', 'green', 'blue', 'orange']
            self.curr_color = 0
            self.ui_results = {}

            # turn off any initial indicator LEDs
            self.__reset_leds()

            # Some delay to wait for LEDs to turn off
            QTimer.singleShot(1000, self.get_led_status)
        except Exception as e:
            QMessageBox.warning(self, 'Indicator LED - Start', str(e), Q_OK)
            self.abort_signal()
    
    # Step 1 end
    def read_device_status(self):
        try:
            self.auto_abort_timer.start()
            self.status_retries -= 1
            # print('--- status retry:', self.status_retries)
            status, content = self.http_manager.read_response('status')
            print('-- status', status)
            if status == 200:
                connection_status = json.loads(str(content, 'utf-8'))
                self.stacker.show_status(connection_status)

                fw_ver = connection_status.get('firmware_version')
                # check version if valid
                self.append_result('fw_version', fw_ver, 'PASS')
                self.bringup_results['fw_version'] = fw_ver

                batt_pct = connection_status.get('battery_level')
                self.stacker.charging_widget.set_old_level(batt_pct)
        
                self.old_batt_lvl = connection_status.get('battery_voltage_mv')
                self.append_result('battery_voltage', self.old_batt_lvl, 'PASS')
                self.bringup_results['batt_mv'] = self.old_batt_lvl

                cust_sn = connection_status.get('serial_number')
                if self.progtest is not None and cust_sn != self.progtest.get('customer_sn'):
                    self.append_result('customer_sn', cust_sn, 'FAIL')
                    self.add_fail_reason('SN_MISMATCH', 'Customer SN did not match records')
                    return
                self.append_result('customer_sn', cust_sn, 'PASS')
                
                lot_num = connection_status.get('lot_number')
                if self.progtest is not None and lot_num != self.progtest.get('lot_num'):
                    self.append_result('lot_number', lot_num, 'FAIL')
                    self.add_fail_reason('LOT_MISMATCH', 'Lot Number did not match records')
                    return
                self.append_result('lot_number', lot_num, 'PASS')

                QTimer.singleShot(1, self.indicator_led_test)
            elif self.status_retries > 0:
                self.http_manager.get('status', 
                                    f'http://{self.device_ip}/status', 
                                    self.read_device_status,
                                    STATUS_DELAY)
            else:
                self.append_result('fw_version', '-', 'FAIL', 'DIAG_FW')
                self.append_result('battery_voltage_mv', '-', 'FAIL', 'DIAG_BATTERY')
                self.bringup_results['fw_version'] = None
                self.bringup_results['batt_mv'] = None
                self.add_fail_reason('STATUS_FAIL')
                return
        except Exception as e:
            QMessageBox.warning(self, 'Device Status', str(e), Q_OK)
            self.abort_signal()

    def fail_catcher(self, fail_reason):
        if self.bt_wifi_retries > 0:
            self.auto_abort_timer.start()
            # print('retrying...', self.bt_wifi_retries)
            self.stacker.bt_widget.progress_status.connect(self.messages.setText)
            self.stacker.wifi_widget.conn_success.connect(self.get_device_status)
            self.bt_wifi_retries -= 1
            self.stacker.start_bt_scan(self.mac_address)
        else:
            self.add_fail_reason(fail_reason)

    # Step 1: Pre-flight Diagnostics
    def get_device_status(self, conn_status):
        try:
            self.auto_abort_timer.start()
            try:
                self.stacker.fail_reason.disconnect(self.fail_catcher)
                self.stacker.fail_reason.connect(self.add_fail_reason)
            except TypeError:
                pass
            try:
                self.stacker.bt_widget.progress_status.disconnect(self.messages.setText)
                self.stacker.wifi_widget.conn_success.disconnect(self.get_device_status)
            except TypeError:
                pass

            if not conn_status:
                self.append_result('ip_address', '-', 'FAIL', 'WIFI_FAIL')
                print('error connecting to AP')
                self.add_fail_reason('WIFI_FAIL')
                return
            
            self.stacker.onTop()
            self.device_ip = self.stacker.bt_widget.final_ip_addr
            # self.unpair_cmd[3] = self.mac_address
            # resp_unpair = subprocess.run(self.unpair_cmd, stdout=subprocess.DEVNULL)
            self.stacker.unpair_bt()

            if not self.device_ip:
                self.append_result('ip_address', '-', 'FAIL', 'WIFI_FAIL')
                self.add_fail_reason('WIFI_FAIL')
                return
            else:
                self.bringup_results['ip_address'] = self.device_ip
                self.append_result('ip_address', self.device_ip, 'PASS')

            self.wifi_timer.start()
            # Check DUT status and diagnostic details
            self.messages.setText('Reading diagnostic status...')
            self.status_retries = 7
            self.http_manager.get('status', 
                                f'http://{self.device_ip}/status', 
                                self.read_device_status,
                                STATUS_DELAY)
        except Exception as e:
            QMessageBox.warning(self, 'DUT Pairing', str(e), Q_OK)
            self.abort_signal()

    # Step 0: DUT Scanning & Pairing
    def get_device_mac(self):
        try:
            # self.auto_abort_timer.start()
            result = self.dbconn.get_ble_mac(self.current_serial)

            if self.oprtr_display.text() == 'D3BUG':
                self.mac_address = 'CC:C8:37:2F:8B:29'
                # self.mac_address = 'cc:c8:37:ab:9a:6d'
                # self.mac_address = '2c:c6:82:4f:1f:93'
                self.progtest = None
            elif 'error' in result:
                self.append_result('bt_mac', '-', 'FAIL', 'NO_MAC')
                self.add_fail_reason('NO_MAC')
                return
            else:
                self.mac_address = result.get('bt_mac')
                self.progtest = result
            
            self.bringup_results['bt_mac'] = self.mac_address
            print(self.mac_address)
            self.append_result('bt_mac', self.mac_address, 'PASS')
            
            self.stacker.onTop()
            try:
                self.stacker.fail_reason.disconnect(self.add_fail_reason)
            except TypeError:
                pass
            self.stacker.fail_reason.connect(self.fail_catcher)
            self.stacker.bt_widget.progress_status.connect(self.messages.setText)
            self.stacker.wifi_widget.conn_success.connect(self.get_device_status)
            self.bt_wifi_retries = 2
            self.stacker.start_bt_scan(self.mac_address)
        except Exception as e:
            QMessageBox.warning(self, 'Device MAC', str(e), Q_OK)
            self.abort_signal()

    def start_test(self):
        try:
            if self.oprtr_display.text() != 'D3BUG' and not self.hw_serial:
                res = QMessageBox.critical(self, 'Error', 'Power Supply not detected', Q_OK)
                return

            try:
                self.serialno_display.textChanged.disconnect()
            except:
                pass

            if self.current_serial == '':
                val = self.validate_serial()
                if not val:
                    return

            self.stacker.reset_holders()
            self.enable_supply(False)

            self.head_details['serial_num'] = self.current_serial.upper()
            self.append_temp('serial_num', self.current_serial.upper(), '-')
            self.head_details['po_num'] = self.ponum_display.text().upper()
            if len(self.config['tester_code']) > 0:
                self.head_details['tester_code'] = self.config['tester_code'].upper()
            self.head_details['operator_en'] = self.oprtr_display.text()
            self.head_details['shift'] = self.shift_display.text()
            self.enable_buttons(False)

            try:
                self.stacker.done_measure.disconnect()
                self.stacker.done_stream.disconnect()
            except TypeError:
                pass

            try:
                self.auto_abort_timer.timeout.disconnect()
                self.auto_abort_timer.timeout.connect(self.internal_retry)
            except:
                pass

            self.stacker.done_measure.connect(self.ft_measure_end)
            self.stacker.done_stream.connect(self.close_stream)
            self.messages.setText("Test in progress")
            self.start_test_time = time.time()
            self.camera_list = ['center']
            
            now = datetime.now()
            self.head_details['date_time'] = now.strftime(r"%Y-%m-%d %H:%M:%S")
            QTimer.singleShot(1, self.get_device_mac)
            
        except Exception as e:
            QMessageBox.warning(self, 'Test Start', str(e), Q_OK)
            self.abort_signal()

    def validate_serial(self):
        self.stacker.wifi_widget.maintain_conn(True)
        try:
            user = self.oprtr_display.text()
            shift = self.shift_display.text()
            if not (user and shift):
                # if self.mode_label.text() == 'PRODUCTION':
                QMessageBox.information(self, 'Info', 'Please login to start testing', buttons=Q_OK)
                QTimer.singleShot(10, self.open_settings)
                self.serialno_display.setText('')
                return False

            self.init_test_variables()
            self.current_serial = self.serialno_display.text().upper()
            if self.current_serial == '':
                QMessageBox.information(self, 'Info', 'Enter serial number to test', buttons=Q_OK)
                self.serialno_display.setFocus()
                return False
            
            if self.mode_label.text() == 'PRODUCTION' and not self.golden_sample.logged():
                # GS has not been tested for the shift
                if self.current_serial != self.golden_sample.serial():
                    # Entered serial is not GS
                    QMessageBox.critical(self, 'Error', 'Please test the Golden Sample first', Q_OK)
                    return False
                else:
                    # Entered serial is GS
                    self.start_test_button.setEnabled(True)
                    return True
            
            db_status = self.dbconn.get_db_status(self.current_serial)
            if 'Database connection error' in db_status.get('error', ''):
                self.stacker.wifi_widget.maintain_conn(True)
                QTimer.singleShot(2000, self.validate_serial)
                return

            if 'error' in db_status and self.mode_label.text() == 'PRODUCTION':
                QMessageBox.warning(self, 'Error', db_status['error'], buttons=Q_OK)
                # if self.mode_label.text() == 'PRODUCTION':
                return False
            print(db_status)
            if db_status.get('need_pass', False) and self.mode_label.text() == 'PRODUCTION':
                text, ok = QInputDialog.getText(self, 'Retest authorization', 'Password:', QLineEdit.EchoMode.Password)
                if ok and text == decrypt(self.config['fa_password']):
                    pass
                else:
                    return False

            po_num = db_status.get('po_num', '')
            self.ponum_display.setText(po_num)
            test_rep = db_status.get('test_rep', 1)

            self.tail_details['test_rep'] = test_rep
            self.start_test_button.setEnabled(True)
            return True
        except Exception as e:
            QMessageBox.warning(self, 'Validate', str(e), Q_OK)

    def load_limits(self):
        filename = self.config['limits_path'] or 'limits.json'
        with open(filename, 'r') as limits_file:
            self.test_limits = json.load(limits_file)

        # ccc = float(self.test_limits['led_luminance']['minimum'])
        # print(ccc)

    def load_config(self):
        parser = configparser.ConfigParser()
        parser.read('Settings.ini')

        self.config = {}
        for key, raw_value in parser['Settings'].items():
            try:
                value = int(raw_value.strip('"'))
            except ValueError:
                value = raw_value.strip('"')
                if value == 'None':
                    value = ''
            self.config[key.lower().replace(' ', '_')] = value

        if 'Database' in parser.sections():
            db_config = {}
            for key, raw_value in parser['Database'].items():
                key_std = key.lower().replace(' ', '_')
                db_config[key_std] = raw_value.strip('"')

            db_model = db_config.get('model', '').upper()
            self.config['database'] = db_config
            self.config['use_lan'] = parser.getboolean('Database', 'LAN')
            self.dbconn = DatabaseConn(self.config['database'])
            self.golden_sample = GoldenSample(db_model, self.config.get('tester_code', ''))
            # self.golden_sample = GoldenSample('Soniquemini', 'LSMPPRGT-01-0004648')
            self.model_display.setText(db_model)
        else:
            self.config['database'] = {}
            self.dbconn = None
            self.golden_sample = None

        if 'Camera' in parser.sections():
            cam_params = {}
            for key, raw_value in parser['Camera'].items():
                key_std = key.lower().replace(' ', '_')
                cam_params[key_std] = int(raw_value.strip('"'))

            self.config['cam_params'] = cam_params
        else:
            self.config['cam_params'] = {}

    def write_csv(self):
        now = datetime.now()
        if self.mode_label.text() == 'DEVELOPMENT':
            dayfile = f"DEV/results_M1_{now.date().isoformat()}.csv"
        else:
            dayfile = f"PROD/results_M1_{now.date().isoformat()}.csv"
        if not os.path.exists(dayfile):
            with open(dayfile, 'w', newline='') as file:
                writer = csv.DictWriter(file, fieldnames=self.csv_headers, extrasaction='ignore')
                writer.writeheader()
    
        with open(dayfile, 'a', newline='') as file:
            writer = csv.DictWriter(file, fieldnames=self.csv_headers, extrasaction='ignore')
            # final = self.head_details | self.all_results | self.tail_details
            final = self.head_details | self.bringup_results | self.tail_details
            writer.writerow(final)

    def closeEvent(self, event):
        response = QMessageBox.question(self, 'Exit app', "Confirm exit?", Q_YES|Q_NO)
        if response == Q_YES:
            self.stacker.destroy()
            event.accept()
        else:
            event.ignore()

if __name__=='__main__':
    # img_stamp = re.compile(rb"\xFF\xD8\xFF\xFE..Lumyo1 ts=(\d+) clk=(\w+) cam=([\w-]+)(\S+)")
    app = QApplication(sys.argv)
    app.setStyle('windowsvista')
    window = MainWindow('v1.1.0.0')
    window.show()

    # Start the event loop.
    sys.exit(app.exec())