"""
Copyright (C) 2025 whitebrise

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
any later version
"""

import socket
import time
import logging
import requests
import json
import threading
import urllib.parse
from abstract_classes import Player, PlayerException


logger = logging.getLogger(__name__)


class Oppo(Player):
    def __init__(self, config: dict):
        super().__init__(config)
        try:
            self._ip = self._config.get('IP')
            self._udp_timeout = self._config.get('UdpTimeout', 10)
            self._auth = self._config.get('Auth', [])
            self._use_nfs = self._config.get('NFSPrefer', True)
            self._udp_server_address = (self._ip, 7624)
            self._http_host = f"http://{self._ip}:436"
            self._mapping_path_list = self._config.get('MappingPath')
            self._force_mount_path = self._config.get('ForceMountPath')
            self._play_start_timeout = self._config.get('PlayStartTimeout', 5)
            self._play_end_timeout = self._config.get('PlayEndTimeout', 5)
            self._device_list = []
            self._on_message = None
            self._on_play_begin = None
            self._on_play_in_progress = None
            self._on_play_end = None
            self._position_ticks = 0
            self._total_ticks = 0
            self._play_status = -1
            self._current_smb_mount = None  # 新增：记录当前已挂载的 (server, smb_share)
        except Exception as e:
            raise PlayerException(e)

    def _open_oppo_http(self):
        """
        开启OPPO HTTP协议
        :return:
        """
        open_http_success = False
        udp_msg = "NOTIFY OREMOTE LOGIN"
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setblocking(False)  # 设置非阻塞模式
        start_time = time.time()
        while True:
            # 发送消息
            sock.sendto(bytes(udp_msg, "utf-8"), self._udp_server_address)
            # 尝试接收响应
            try:
                data, server = sock.recvfrom(1024)
                msg = data.decode("utf-8")
                if "REPORT ADDRESS TO OREMOTE" in msg:
                    open_http_success = True
                    logger.debug("open the oppo http success")
                    break
            except BlockingIOError:
                # 如果没有数据则继续发送
                time.sleep(1)  # 等待 1 秒再重试
            except Exception:
                break
            # 检查是否超时
            if time.time() - start_time > self._udp_timeout:
                logger.error(f"open the oppo http failed, timeout: {self._udp_timeout}s")
                break
        sock.close()
        return open_http_success

    @staticmethod
    def dict_to_url_encoded_json(data: dict) -> str:
        return urllib.parse.quote(json.dumps(data))

    @staticmethod
    def extract_path_parts(path: str):
        # 统一斜杠并过滤掉所有空段（彻底解决 /// 或缺少前导斜杠的问题）
        normalized = path.replace("\\", "/")
        parts = [p for p in normalized.split("/") if p]
        if len(parts) < 3:
            raise PlayerException(f"Invalid network path format (expected /server/share/file): {path}")
        server = parts[0]
        filename = parts[-1]
        folder = "/".join(parts[1:-1])
        return server, folder, filename

    def _sign_in(self):
        """
        oppo认证
        :return:
        """
        try:
            params = {
                "appIconType": 1,
                "appIpAddress": "192.168.1.8",
            }
            url = self._http_host + "/signin?" + self.dict_to_url_encoded_json(params)
            res = requests.get(url, timeout=5)
            if res.status_code == 200:
                result = res.json()
                if "success" in result and result["success"]:
                    return True
            logger.error(f"sign in the oppo http failed, reason: {res.text}")
        except Exception as e:
            logger.error(f"sign in the oppo http exception, error: {e}")
        return False

    def _get_device_list(self):
        """
        获取网络设备列表
        :return:
        """
        try:
            url = self._http_host + "/getdevicelist"
            res = requests.get(url, timeout=5)
            if res.status_code == 200:
                result = res.json()
                if "success" in result and result["success"]:
                    return result["devicelist"]
            logger.error(f"get device list failed, reason: {res.text}")
        except Exception as e:
            logger.error(f"get device list exception, error: {e}")
        return None

    def _login_samba_with_out_id(self, host):
        """
        登录smb
        :param host:
        :return:
        """
        try:
            params = {
                "serverName": host,
            }
            url = self._http_host + "/loginSambaWithOutID?" + self.dict_to_url_encoded_json(params)
            res = requests.get(url, timeout=5)
            if res.status_code == 200:
                result = res.json()
                if "success" in result and result["success"]:
                    return True
                else:
                    logger.error(f"login samba failed, reason: {res.text}")
                    return result.get("retInfo", f"unknown error, raw={res.text}")
            logger.error(f"login samba failed, reason: {res.text}")
        except Exception as e:
            logger.error(f"login samba exception, error: {e}")
        return "unexpected error"
    def _mount_shared_folder(self, host, folder, username, password):
        """
        挂载smb目录
        :return:
        """
        try:
            params = {
                "server": host,
                "folder": folder,
                "bWithID": 1,
                "userName": username,
                "password": password,
                "bRememberID": 1
            }
            url = self._http_host + "/mountSharedFolder?" + self.dict_to_url_encoded_json(params)
            res = requests.get(url, timeout=5)
            if res.status_code == 200:
                result = res.json()
                if "success" in result and result["success"]:
                    return True
                else:
                    logger.error(f"mount samba shared folder failed, reason: {res.text}")
                    return result.get("retInfo", f"unknown error, raw={res.text}")
            logger.error(f"mount samba shared folder failed, reason: {res.text}")
        except Exception as e:
            logger.error(f"mount samba shared folder exception, error: {e}")
        return "unexpected error"
        
    def _send_remote_key(self, key_name: str):
        """
        发送 OPPO 虚拟遥控器按键指令（如 HOME），强制退出文件浏览层释放 SMB 句柄
        """
        try:
            params = {"key": key_name}
            url = self._http_host + "/sendremotekey?" + self.dict_to_url_encoded_json(params)
            res = requests.get(url, timeout=5)
            logger.debug(f"send remote key {key_name} result: {res.text}")
        except Exception as e:
            logger.error(f"send remote key {key_name} exception: {e}")

    def _unmount_shared_folder(self, host, folder):
        """
        主动卸载 OPPO 已挂载的 SMB 共享目录
        """
        try:
            params = {
                "server": host,
                "folder": folder
            }
            url = self._http_host + "/unmountSharedFolder?" + self.dict_to_url_encoded_json(params)
            res = requests.get(url, timeout=5)
            logger.debug(f"unmount smb shared folder result: {res.text}")
        except Exception as e:
            logger.error(f"unmount smb shared folder exception: {e}")


    def _get_samba_share_folder_list(self):
        """
        获取挂载的smb目录
        :return:
        """
        try:
            url = self._http_host + "/getSambaShareFolderlist"
            res = requests.get(url, timeout=5)
            b = res.content.rsplit(b'\x01')
            files = []
            num = 1
            for c in b:
                c = c.split(b'\x02')[0]
                if True:
                    index = 0
                    ult = 0
                    d = c
                    while index != -1:
                        index = c.find(b'\x00', index)
                        if index == -1:
                            d = d[ult:]
                        else:
                            ult = index + 1
                            index = index + 1
                    e = d.decode('utf-8')
                    if e != '':
                        file = {"id": num, "folder": e}
                        num = num + 1
                        files.append(file)
            return files
        except Exception as e:
            logger.error(f"get samba share folder failed, error: {e}")
        return None

    def _get_nfs_share_folder_list(self):
        """
        获取挂载的nfs目录
        :return:
        """
        try:
            url = self._http_host + "/getNfsShareFolderlist"
            res = requests.get(url, timeout=5)
            #print(res.text)
            logger.debug("raw response: {}".format(res.text))
            b = res.content.rsplit(b'\x01')
            files = []
            num = 1
            for c in b:
                c = c.split(b'\x02')[0]
                if True:
                    index = 0
                    ult = 0
                    d = c
                    while index != -1:
                        index = c.find(b'\x00', index)
                        if index == -1:
                            d = d[ult:]
                        else:
                            ult = index + 1
                            index = index + 1
                    e = d.decode('utf-8')
                    if e != '':
                        file = {"id": num, "folder": e}
                        num = num + 1
                        files.append(file)
            return files
        except Exception as e:
            logger.error(f"get nfs share folder failed, error: {e}")
        return None

    def _get_file_list(self, path):
        """
        获取挂载的文件目录
        :return:
        """
        try:
            params = {
                "mediatype": 3,
                "flag": 1,
                "filetype": 1,
                "path": path,
            }
            url = self._http_host + "/getfilelist?" + self.dict_to_url_encoded_json(params)
            res = requests.get(url, timeout=5)
            #print(res.text)
            logger.debug("raw response: {}".format(res.text))
            b = res.content.rsplit(b'\x01')
            files = []
            num = 1
            for c in b:
                c = c.split(b'\x02')[0]
                if True:
                    index = 0
                    ult = 0
                    d = c
                    while index != -1:
                        index = c.find(b'\x00', index)
                        if index == -1:
                            d = d[ult:]
                        else:
                            ult = index + 1
                            index = index + 1
                    e = d.decode('utf-8')
                    if e != '':
                        file = {"id": num, "folder": e}
                        num = num + 1
                        files.append(file)
            return files
        except Exception as e:
            logger.error(f"get share folder failed, error: {e}")
        return None
  
    def _login_nfs(self, host):
        """
        登录nfs
        :param host:
        :return:
        """
        try:
            params = {
                "serverName": host
            }
            url = self._http_host + "/loginNfsServer?" + self.dict_to_url_encoded_json(params)
            res = requests.get(url, timeout=5)
            if res.status_code == 200:
                result = res.json()
                if "success" in result and result["success"]:
                    return True
                else:
                    logger.error(f"login nfs failed, reason: {res.text}")
                    return result.get("retInfo", f"unknown error, raw={res.text}")
            logger.error(f"login nfs failed, reason: {res.text}")
        except Exception as e:
            logger.error(f"login nfs exception, error: {e}")
        return "unexpected error"

    def _mount_nfs_shared_folder(self, host, folder):
        """
        挂载nfs目录
        :param host:
        :param folder:
        :return:
        """
        try:
            params = {
                "server": host,
                "folder": folder,
            }
            logger.debug("mount path, {}".format(params))
            url = self._http_host + "/mountNfsSharedFolder?" + self.dict_to_url_encoded_json(params)
            res = requests.get(url, timeout=5)
            if res.status_code == 200:
                result = res.json()
                if "success" in result and result["success"]:
                    return True
                else:
                    logger.error(f"mount nfs share folder failed, reason: {res.text}")
                    return result.get("retInfo", f"unknown error, raw={res.text}")
            logger.error(f"mount nfs share folder failed, reason: {res.text}")
        except Exception as e:
            logger.error(f"mount nfs share folder exception, error: {e}")
        return "unexpected error"
        
    def _check_folder_has_bdmv(self, nfs_prefer, path):
        """
        播放bdmv
        """
        try:
            clean_path = path.lstrip("/")
            params = {
                "folderpath": f"/mnt/nfs1/{clean_path}" if nfs_prefer else f"/mnt/cifs1/{clean_path}",
            }
            url = self._http_host + "/checkfolderhasbdmv?" + self.dict_to_url_encoded_json(params)
            res = requests.get(url, timeout=5)
            if res.status_code == 200:
                result = res.json()
                if "success" in result and result["success"]:
                    return True
            logger.error("play bdmv folder failed, reason: {}, path: {}".format(res.text, params["folderpath"]))
        except Exception as e:
            logger.error(f"play bdmv folder exception, error: {e}")
        return False

    def _play_normal_file(self, nfs_prefer, path):
        """
        播放文件
        """
        try:
            clean_path = path.lstrip("/")
            params = {
                "path": f"/mnt/nfs1/{clean_path}" if nfs_prefer else f"/mnt/cifs1/{clean_path}",
                "playMode": 0,
                "extraNetPath": "192.168.2.221",
                "appDeviceType": 2,
                "type": 1,
                "index": 0
            }
            url = self._http_host + "/playnormalfile?" + self.dict_to_url_encoded_json(params)
            res = requests.get(url, timeout=5)
            if res.status_code == 200:
                result = res.json()
                if "success" in result and result["success"]:
                    return True
            logger.error("play file failed, reason: {}, path: {}".format(res.text, params))
        except Exception as e:
            logger.error(f"play file exception, error: {e}")
        return False

    def _get_movie_play_info(self):
        """
        获取正在播放的影片信息
        :return:
        """
        try:
            url = self._http_host + "/getmovieplayinfo"
            res = requests.get(url, timeout=5)
            if res.status_code == 200:
                result = res.json()
                if "success" in result and result["success"]:
                    return result
        except Exception as e:
            logger.error(f"get samba share folder failed, error: {e}")
        return None

    def _get_playing_time(self):
        """
        获取播放时间
        :return:
        """
        try:
            url = self._http_host + "/getplayingtime"
            res = requests.get(url, timeout=5)
            if res.status_code == 200:
                result = res.json()
                if "success" in result and result["success"]:
                    if result["cur_time"] > 0:
                        self._position_ticks = result["cur_time"] * 10000000
                    if result["total_time"] > 0:
                        self._total_ticks = result["total_time"] * 10000000
                    return True
        except Exception as e:
            logger.error(f"get samba share folder failed, error: {e}")
        return None

    def _get_global_info(self):
        """
        获取全局信息
        :return:
        """
        try:
            url = self._http_host + "/getglobalinfo"
            res = requests.get(url, timeout=5)
            if res.status_code == 200:
                result = res.json()
                if "success" in result and result["success"]:
                    return result
        except Exception as e:
            logger.error(f"get samba share folder failed, error: {e}")
        return None

    def _track_play_status(self):
        """
        跟踪播放进度
        :return:
        """
        self._play_status = 0
        last_qry_time = time.time()
        last_report_time = 0
        timeout = 5
        while True:
            time.sleep(1)
            global_info = self._get_global_info()
            if global_info is None:
                if time.time() - last_qry_time > timeout:
                    break
                else:
                    continue
            if self._play_status == 0:
                if global_info["is_video_playing"] is True:
                    self._play_status = 1
                    self._on_play_begin()
            elif self._play_status == 1:
                if global_info["is_video_playing"] is True:
                    if time.time() - last_report_time > 60:
                        self._get_playing_time()
                        self._on_play_in_progress(position_ticks=self._position_ticks, total_ticks=self._total_ticks)
                        last_report_time = time.time()
                else:
                    break
            last_qry_time = time.time()
        # 报告已结束
        self._on_play_end(position_ticks=self._position_ticks, total_ticks=self._total_ticks)

        # 【新增】SMB 模式下，播放结束时主动退回主界面并卸载挂载，彻底释放smbd 文件锁
        if not self._use_nfs and self._current_smb_mount is not None:
            sever, smb_share = self._current_smb_mount
            self._send_remote_key("HOME")
            time.sleep(0.5)
            self._unmount_shared_folder(sever, smb_share)
            self._current_smb_mount = None

        self._position_ticks = 0
        self._total_ticks = 0
        self._play_status = -1


    def _wait_for_get_device_list(self):
        """
        等待获取所有协议和目录
        :return:
        """
        #while True:
        try:
            if self._open_oppo_http() is True and self._sign_in() is True:
                device_list = self._get_device_list()
                if device_list is not None and len(device_list) > 0:
                    self._device_list = device_list
        except Exception as e:
            logger.error(f"get device_list exception, error: {e}")
            #finally:
            #    time.sleep(5)

    def start_before(self, **kwargs):
        """
        启动前
        :return:
        """
        thread = threading.Thread(target=self._wait_for_get_device_list)
        thread.daemon = True
        thread.start()

    def play(self, media_path: str, container, on_message, on_play_begin, on_play_in_progress, on_play_end, **kwargs):
        """
        播放影片
        """
        if self._play_status >= 0:
            return on_message("Notification", "movie is playing or prepare to playing, wait!")

        # 统一分隔符与连续斜杠
        media_path = "/".join(p for p in media_path.replace("\\", "/").split("/") if p)
        if not media_path.startswith("/"):
            media_path = "/" + media_path

        real_path = media_path
        for mapping_path in (self._mapping_path_list or []):
            raw_media = mapping_path.get("Media", "")
            target = mapping_path.get("NFS", "") if self._use_nfs else mapping_path.get("SMB", "")
            if not raw_media or not target:
                continue

            media_prefix = "/" + "/".join(p for p in raw_media.replace("\\", "/").split("/") if p)
            target_prefix = "/" + "/".join(p for p in target.replace("\\", "/").split("/") if p)

            if real_path == media_prefix or real_path.startswith(media_prefix + "/"):
                real_path = target_prefix + real_path[len(media_prefix):]
                break

        logger.debug("transfer path, from: {}, to: {}".format(media_path, real_path))

        try:
            sever, folder, file = self.extract_path_parts(real_path)
        except PlayerException as e:
            return on_message("Error", str(e))

        if self._force_mount_path:
            clean_force = self._force_mount_path.replace("\\", "/").strip("/")
            if folder == clean_force or folder.startswith(clean_force + "/"):
                remain_path = folder[len(clean_force):].lstrip("/")
                file = f"{remain_path}/{file}" if remain_path else file
                folder = clean_force

        logger.debug("curt path, sever: {}, folder: {}, file: {}".format(sever, folder, file))

        if self._use_nfs is True:
            login_result = self._login_nfs(sever)
            if login_result is not True:
                return on_message("Error", "cannot login nfs, {}".format(login_result))
            mount_result = self._mount_nfs_shared_folder(sever, folder)
            if mount_result is not True:
                return on_message("Error", "cannot mount nfs folder, {}".format(mount_result))
            time.sleep(0.5)
        else:
            folder_parts = folder.split("/", 1)
            smb_share = folder_parts[0]
            sub_path = folder_parts[1] if len(folder_parts) > 1 else ""
            logger.debug("smb share: {}, sub path: {}".format(smb_share, sub_path))

            # 只有当服务器或共享根目录发生变化时，才重新登录和挂载，避免重复挂载同一个共享导致缓存错乱
            if self._current_smb_mount != (sever, smb_share):
                login_result = self._login_samba_with_out_id(sever)
                if login_result is not True:
                    logger.warning(f"login samba without id failed: {login_result}, continue anyway")

                used_key = None
                mount_info = ''
                for auth_item in self._auth:
                    mount_result = self._mount_shared_folder(sever, smb_share, auth_item["Username"], auth_item["Password"])
                    if mount_result is True:
                        used_key = auth_item
                        break
                    else:
                        mount_info += ", " + str(mount_result)
                if used_key is None:
                    self._current_smb_mount = None
                    return on_message("Error", "cannot mount smb folder{}".format(mount_info))
                self._auth.remove(used_key)
                self._auth.append(used_key)
                self._current_smb_mount = (sever, smb_share)
                time.sleep(0.5)

            if sub_path:
                file = sub_path + "/" + file

        # 辅助内联循环：逐级进入目录刷新 OPPO 缓存
        def _preload():
            cur = "/mnt/nfs1" if self._use_nfs else "/mnt/cifs1"
            self._get_file_list(cur)
            for p in file.strip("/").split("/")[:-1]:
                if p:
                    cur = f"{cur}/{p}"
                    self._get_file_list(cur)

        # 关键修复：每次播放新文件前，必须无条件执行一次 _preload() 刷新目标文件夹的文件列表
        _preload()
        time.sleep(0.5)

        if container != "bluray":
            if not self._play_normal_file(self._use_nfs, file):
                # 如果因为 OPPO 休眠或断连导致失败，重置挂载状态并重试一次
                self._current_smb_mount = None
                return on_message("Error", "cannot play normal file, {}".format(media_path))
        else:
            if not self._check_folder_has_bdmv(self._use_nfs, file.strip("/")):
                self._current_smb_mount = None
                return on_message("Error", "cannot play bdmv folder, {}".format(media_path))

           # logger.debug("cifs1 content: {}".format(self._get_file_list("/mnt/cifs1")))

        self._on_message = on_message
        self._on_play_begin = on_play_begin
        self._on_play_in_progress = on_play_in_progress
        self._on_play_end = on_play_end
        thread = threading.Thread(target=self._track_play_status)
        thread.daemon = True
        thread.start()
        return True
