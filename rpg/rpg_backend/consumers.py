import json
import uuid
from channels.db import database_sync_to_async
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.urls import reverse
from channels.generic.websocket import AsyncWebsocketConsumer
from .hub import get_hub_language, get_hub_payload_for_language, get_hub_texts_for_language, get_hub_actions_for_language
from .tables import get_table_texts_for_language, get_table_payload_for_language
from .social import get_social_texts_for_language, get_social_menu, get_friends_menu
from .worlds import get_worlds_texts_for_language
from .sheets import get_sheets_texts_for_language
from .deities import get_deities_texts_for_language
from .materias import get_materias_texts_for_language
from .items import get_items_texts_for_language
from .diaries import get_diaries_texts_for_language
from . import presence
from . import game
from .sounds import (
	SOUND_TABLE_CREATED,
	SOUND_TABLE_JOINED,
	SOUND_TABLE_LEAVED,
	SOUND_CHAT_MESSAGE,
	SOUND_PRIVATE_MESSAGE,
	SOUND_PLAYER_CONNECTED,
	SOUND_PLAYER_DISCONNECTED,
	SOUND_DICE_ROLL,
	SOUND_COIN_FLIP,
)

@database_sync_to_async
def get_consumer_language(user):
	return get_hub_language(user)

@database_sync_to_async
def get_user_by_username(username):
	User=get_user_model()
	try:
		return User.objects.get(username=username)
	except User.DoesNotExist:
		return None

@database_sync_to_async
def delete_table_by_token(token):
	from .models import Table
	Table.objects.filter(token=token).delete()

def parse_command(message, prefix):
	if not message.startswith(prefix+" "):
		return None
	rest=message[len(prefix)+1:].strip()
	return rest or None


class BaseJsonConsumer(AsyncWebsocketConsumer):
	async def send_json(self, data):
		await self.send(text_data=json.dumps(data, ensure_ascii=False))

	async def send_error_json(self, message):
		await self.send_json({"type": "error", "message": message})

	def build_export_actions(self, content_type, obj_id, texts):
		return [
			{"type":"download","url":reverse("export_document",kwargs={"content_type":content_type,"obj_id":obj_id,"fmt":"txt"}),"label":texts["export_format_txt"]},
			{"type":"download","url":reverse("export_document",kwargs={"content_type":content_type,"obj_id":obj_id,"fmt":"md"}),"label":texts["export_format_md"]},
			{"type":"download","url":reverse("export_document",kwargs={"content_type":content_type,"obj_id":obj_id,"fmt":"html"}),"label":texts["export_format_html"]},
		]

	async def send_form(self, title, fields, action, submit_label, cancel_action=None, cancel_label=None, cancel_data=None, message=None):
		payload={"type":"hub.form","title":title,"fields":fields,"action":action,"submit_label":submit_label}
		if cancel_action:
			payload["cancel_action"]=cancel_action
			payload["cancel_label"]=cancel_label
			if cancel_data:
				payload["cancel_data"]=cancel_data
		if message:
			payload["message"]=message
		await self.send_json(payload)

	async def receive_json(self, text_data):
		try:
			return json.loads(text_data)
		except json.JSONDecodeError:
			await self.send_error_json("invalid_json")
			return None

	async def join_personal_group(self):
		self.personal_group=f"user_{self.user.id}"
		await self.channel_layer.group_add(self.personal_group, self.channel_name)

	async def leave_personal_group(self):
		await self.channel_layer.group_discard(self.personal_group, self.channel_name)

	async def join_global_presence(self, location, table_owner=None):
		already_online=await presence.get_user_presence(self.user.id) is not None
		await presence.user_connected(self.user.id, self.user.username, location, table_owner)
		if already_online:
			return
		was_seen=await presence.has_been_seen(self.user.id)
		if not was_seen:
			await presence.mark_seen(self.user.id)
		key="player_reconnected" if was_seen else "player_connected"
		friend_ids=await self.db_get_friend_ids()
		for friend_id in friend_ids:
			await self.channel_layer.group_send(f"user_{friend_id}", {
				"type": "receive.translated.message",
				"namespace": "hub",
				"key": key,
				"params": {"username": self.user.username},
				"sound": SOUND_PLAYER_CONNECTED,
			})

	async def leave_global_presence(self):
		intentional=getattr(self, "intentional_disconnect", False)
		friend_ids=await self.db_get_friend_ids()
		await presence.user_disconnected(self.user.id)
		if intentional:
			await presence.clear_seen(self.user.id)
			key="player_disconnected"
		else:
			key="player_connection_lost"
		for friend_id in friend_ids:
			await self.channel_layer.group_send(f"user_{friend_id}", {
				"type": "receive.translated.message",
				"namespace": "hub",
				"key": key,
				"params": {"username": self.user.username},
				"sound": SOUND_PLAYER_DISCONNECTED,
			})

	async def forward_json(self, event):
		await self.send_json(event["data"])

	async def receive_translated_message(self, event):
		from .i18n import load_translations
		texts=load_translations(event["namespace"], self.language)
		message=texts[event["key"]].format(**event.get("params", {}))
		payload={"type": "hub.history", "message": message}
		if "sound" in event:
			payload["sound"]=event["sound"]
		await self.send_json(payload)

	@database_sync_to_async
	def set_session_table_token(self, token):
		self.scope["session"]["current_table_token"]=token
		self.scope["session"].save()

	@database_sync_to_async
	def clear_session_table_token(self):
		if "current_table_token" in self.scope["session"]:
			del self.scope["session"]["current_table_token"]
			self.scope["session"].save()

	async def handle_private_message(self, raw_message, texts):
		rest=raw_message[1:]
		if rest.startswith("@"):
			content=rest[1:].strip()
			target=getattr(self, "last_pm_target", None)
			if not target:
				await self.send_json({"type": "hub.history", "message": texts["private_no_target"]})
				return
		elif not rest or rest[0]==" ":
			content=rest.strip()
			target=getattr(self, "last_pm_sender", None)
			if not target:
				await self.send_json({"type": "hub.history", "message": texts["private_no_sender"]})
				return
		else:
			parts=rest.split(" ", 1)
			target=parts[0]
			content=parts[1].strip() if len(parts)>1 else ""
			if not content:
				await self.send_json({"type": "hub.history", "message": texts["private_message_format"]})
				return
			self.last_pm_target=target
		if not content:
			await self.send_json({"type": "hub.history", "message": texts["private_message_format"]})
			return
		recipient=await get_user_by_username(target)
		if recipient is None:
			await self.send_json({"type": "hub.history", "message": texts["private_message_user_not_found"]})
			return
		if await presence.get_user_presence(recipient.id) is None:
			await self.send_json({"type": "hub.history", "message": texts["private_message_user_offline"]})
			return
		await self.channel_layer.group_send(f"user_{recipient.id}", {
			"type": "receive.private.message",
			"from_username": self.user.username,
			"message": content,
		})
		await self.send_json({
			"type": "hub.history",
			"message": texts["private_message_sent"].format(username=target, message=content),
			"sound": SOUND_PRIVATE_MESSAGE,
		})

	async def receive_private_message(self, event):
		self.last_pm_sender=event["from_username"]
		texts=get_hub_texts_for_language(self.language)
		await self.send_json({
			"type": "message.private",
			"message": texts["private_message_from"].format(username=event["from_username"], message=event["message"]),
			"sound": SOUND_PRIVATE_MESSAGE,
		})


	@database_sync_to_async
	def db_get_friend_ids(self):
		from .models import Friendship
		return list(Friendship.objects.filter(user=self.user).values_list("friend_id", flat=True))


class HubConsumer(BaseJsonConsumer):
	async def connect(self):
		self.user=self.scope["user"]
		if self.user.is_anonymous:
			await self.close()
			return
		self.language=await get_consumer_language(self.user)
		self.wizard=None
		self.form_context=None
		await presence.claim_connection(self.user.id, self.channel_name)
		await self.join_personal_group()
		await self.join_global_presence("hub")
		await self.accept()
		await self.send_json(get_hub_payload_for_language(self.language, reverse("logout"), reverse("landing_auto")))

	async def disconnect(self, close_code):
		if hasattr(self, "personal_group"):
			await self.leave_personal_group()
		if hasattr(self, "user") and not self.user.is_anonymous:
			if await presence.is_current_connection(self.user.id, self.channel_name):
				await presence.release_connection(self.user.id, self.channel_name)
				await self.leave_global_presence()

	async def send_friends_menu(self):
		count=await self.db_get_pending_requests_count()
		await self.send_json(get_friends_menu(self.language, count))

	async def receive(self, text_data=None, bytes_data=None):
		if text_data is None:
			return
		data=await self.receive_json(text_data)
		if data is None:
			return
		event=data.get("type")
		texts=get_hub_texts_for_language(self.language)

		if event=="hub.exit":
			self.intentional_disconnect=True
			await self.close()
			return

		if event=="hub.disconnect":
			self.intentional_disconnect=True
			await self.close()
			return

		if event=="hub.main":
			await self.send_json({
				"type": "hub.menu",
				"actions": get_hub_actions_for_language(self.language, reverse("logout"), reverse("landing_auto")),
			})
			return

		if event=="table.create":
			table=await self.db_create_table()
			await self.send_json({
				"type": "table.created",
				"table_token": str(table.token),
				"message": texts["table_created"],
				"sound": SOUND_TABLE_CREATED,
			})
			return

		if event=="table.list":
			public, invited=await self.db_list_tables()
			tables=[]
			for t in public:
				token=str(t.token)
				if await game.get_player_count(token)==0:
					await delete_table_by_token(token)
					continue
				if not await game.is_in_progress(token):
					tables.append({"token": token, "owner": t.owner.username, "label": texts["table_list_label"].format(owner=t.owner.username), "invited": False})
			for t in invited:
				token=str(t.token)
				if await game.get_player_count(token)==0:
					await delete_table_by_token(token)
					continue
				if not await game.is_in_progress(token):
					tables.append({"token": token, "owner": t.owner.username, "label": texts["table_list_label_invited"].format(owner=t.owner.username), "invited": True})
			await self.send_json({
				"type": "hub.table_list",
				"tables": tables,
				"empty_message": texts["table_list_empty"],
				"cancel_label": texts["table_list_cancel"],
			})
			return

		if event=="table.join":
			table_token=data.get("table_token")
			if not table_token:
				return
			table, error=await self.db_join_table(table_token)
			if error:
				await self.send_json({"type": "hub.history", "message": texts["table_not_found"]})
				return
			await self.send_json({
				"type": "table.joined",
				"table_token": str(table.token),
				"owner": table.owner.username,
				"message": texts["table_joined"].format(owner=table.owner.username),
				"sound": SOUND_TABLE_JOINED,
			})
			return

		if event=="hub.chat":
			message=data.get("message", "").strip()
			if not message:
				return
			if message.startswith("@"):
				await self.handle_private_message(message, texts)
			else:
				await self.send_json({"type": "hub.history", "message": texts["hub_chat_only_private"]})
			return

		if event=="social.open":
			await self.send_json(get_social_menu(self.language))
			return

		if event=="friends.open":
			await self.send_friends_menu()
			return

		if event=="friends.list":
			stexts=get_social_texts_for_language(self.language)
			friends=await self.db_get_friends()
			if not friends:
				await self.send_json({"type": "hub.history", "message": stexts["no_friends"]})
				await self.send_json({"type": "hub.menu", "actions": [{"type": "friends.open", "label": stexts["friends_back_to_friends"]}]})
			else:
				actions=[]
				for friend_id,username in friends:
					p=await presence.get_user_presence(friend_id)
					if p is None:
						label=stexts["friend_offline"].format(username=username)
					elif p["location"]=="hub":
						label=stexts["friend_online_hub"].format(username=username)
					else:
						label=stexts["friend_online_table"].format(username=username,owner=p.get("table_owner") or "")
					actions.append({"type": "friends.noop", "label": label})
				actions.append({"type": "friends.open", "label": stexts["friends_back_to_friends"]})
				await self.send_json({"type": "hub.menu", "actions": actions})
			return

		if event=="friends.noop":
			return

		if event=="friends.add.open":
			stexts=get_social_texts_for_language(self.language)
			online=await presence.get_online_excluding(self.user.id)
			if not online:
				await self.send_json({"type": "hub.history", "message": stexts["no_online_players"]})
				await self.send_json({"type": "hub.menu", "actions": [{"type": "friends.open", "label": stexts["friends_back_to_friends"]}]})
				return
			friend_ids,pending_ids=await self.db_get_friend_and_pending_ids()
			actions=[]
			for uid,data in online.items():
				if uid in friend_ids or uid in pending_ids:
					continue
				if data["location"]=="hub":
					label=stexts["add_player_hub"].format(username=data["username"])
				else:
					label=stexts["add_player_table"].format(username=data["username"],owner=data.get("table_owner") or "")
				actions.append({"type":"friends.add.request","user_id":uid,"label":label})
			if not actions:
				await self.send_json({"type": "hub.history", "message": stexts["no_online_players"]})
				await self.send_json({"type": "hub.menu", "actions": [{"type": "friends.open", "label": stexts["friends_back_to_friends"]}]})
				return
			actions.append({"type": "friends.open", "label": stexts["friends_back_to_friends"]})
			await self.send_json({"type": "hub.menu", "actions": actions})
			return

		if event=="friends.add.request":
			stexts=get_social_texts_for_language(self.language)
			user_id=data.get("user_id")
			if not user_id:
				return
			target, error=await self.db_send_friend_request(user_id)
			if error=="not_found":
				await self.send_json({"type": "hub.history", "message": stexts["friend_not_found"]})
			elif error=="already_friends":
				await self.send_json({"type": "hub.history", "message": stexts["friend_request_already_friends"].format(username=target.username)})
			elif error=="already_sent":
				await self.send_json({"type": "hub.history", "message": stexts["friend_request_already_sent"].format(username=target.username)})
			else:
				await self.send_json({"type": "hub.history", "message": stexts["friend_request_sent"].format(username=target.username)})
				await self.channel_layer.group_send(f"user_{target.id}", {
					"type": "receive.translated.message",
					"namespace": "social",
					"key": "friend_request_received_notification",
					"params": {"username": self.user.username},
				})
			await self.send_friends_menu()
			return

		if event=="friends.remove.open":
			stexts=get_social_texts_for_language(self.language)
			friends=await self.db_get_friends_for_remove()
			if not friends:
				await self.send_json({"type": "hub.history", "message": stexts["no_friends_to_remove"]})
				await self.send_json({"type": "hub.menu", "actions": [{"type": "friends.open", "label": stexts["friends_back_to_friends"]}]})
				return
			actions=[{"type": "friends.remove.confirm", "user_id": f.friend.id, "label": stexts["remove_friend_label"].format(username=f.friend.username)} for f in friends]
			actions.append({"type": "friends.open", "label": stexts["friends_back_to_friends"]})
			await self.send_json({"type": "hub.menu", "actions": actions})
			return

		if event=="friends.remove.confirm":
			stexts=get_social_texts_for_language(self.language)
			user_id=data.get("user_id")
			if not user_id:
				return
			target, error=await self.db_remove_friend(user_id)
			if error:
				await self.send_json({"type": "hub.history", "message": stexts["friend_not_found"]})
			else:
				await self.send_json({"type": "hub.history", "message": stexts["friend_removed"].format(username=target.username)})
			await self.send_friends_menu()
			return

		if event=="friends.requests.open":
			stexts=get_social_texts_for_language(self.language)
			requests=await self.db_get_pending_requests()
			if not requests:
				await self.send_json({"type": "hub.history", "message": stexts["no_pending_requests"]})
				await self.send_json({"type": "hub.menu", "actions": [{"type": "friends.open", "label": stexts["friends_back_to_friends"]}]})
				return
			actions=[]
			for req in requests:
				actions.append({"type": "friends.request.accept", "request_id": req.id, "label": stexts["accept_request_label"].format(username=req.sender.username)})
				actions.append({"type": "friends.request.decline", "request_id": req.id, "label": stexts["decline_request_label"].format(username=req.sender.username)})
			actions.append({"type": "friends.open", "label": stexts["friends_back_to_friends"]})
			await self.send_json({"type": "hub.menu", "actions": actions})
			return

		if event=="friends.request.accept":
			stexts=get_social_texts_for_language(self.language)
			request_id=data.get("request_id")
			if not request_id:
				return
			sender, error=await self.db_accept_request(request_id)
			if error:
				await self.send_json({"type": "hub.history", "message": stexts["friend_request_not_found"]})
			else:
				await self.send_json({"type": "hub.history", "message": stexts["friend_request_accepted"].format(username=sender.username)})
				await self.channel_layer.group_send(f"user_{sender.id}", {
					"type": "receive.translated.message",
					"namespace": "social",
					"key": "friend_request_accepted_notification",
					"params": {"username": self.user.username},
				})
			await self.send_friends_menu()
			return

		if event=="friends.request.decline":
			stexts=get_social_texts_for_language(self.language)
			request_id=data.get("request_id")
			if not request_id:
				return
			sender, error=await self.db_decline_request(request_id)
			if error:
				await self.send_json({"type": "hub.history", "message": stexts["friend_request_not_found"]})
			else:
				await self.send_json({"type": "hub.history", "message": stexts["friend_request_declined"].format(username=sender.username)})
			await self.send_friends_menu()
			return

		if event=="world.open":
			wtexts=get_worlds_texts_for_language(self.language)
			await self.send_json({"type":"hub.menu","actions":[
				{"type":"world.list","label":wtexts["world_list_label"]},
				{"type":"world.create","label":wtexts["world_create_label"]},
				{"type":"world.browse_published","label":wtexts["world_browse_published_label"]},
				{"type":"hub.main","label":wtexts["world_back_label"]},
			]})
			return

		if event=="world.browse_published":
			wtexts=get_worlds_texts_for_language(self.language)
			worlds=await self.db_list_published_worlds()
			if not worlds:
				await self.send_json({"type":"hub.history","message":wtexts["world_browse_published_empty"]})
			actions=[{"type":"world.public_view","world_id":w.id,"label":wtexts["world_owner_suffix"].format(nome=w.nome,owner=w.owner.username)} for w in worlds]
			actions.append({"type":"world.open","label":wtexts["world_back_label"]})
			await self.send_json({"type":"hub.menu","actions":actions})
			return

		if event=="world.public_view":
			await self.send_world_public_view(data.get("world_id"))
			return

		if event=="world.fork":
			wtexts=get_worlds_texts_for_language(self.language)
			world=await self.db_fork_world(data.get("world_id"))
			if world is None:
				await self.send_json({"type":"hub.history","message":wtexts["world_fork_not_allowed"]})
				return
			await self.send_json({"type":"hub.history","message":wtexts["world_fork_success"].format(nome=world.nome)})
			await self.send_world_list()
			return

		if event=="world.publish.open":
			wtexts=get_worlds_texts_for_language(self.language)
			world=await self.db_get_world(data.get("world_id"))
			if world is None:
				await self.send_json({"type":"hub.history","message":wtexts["world_not_found"]})
				return
			def label(status,text):
				return text+wtexts["world_publish_current_suffix"] if world.publish_status==status else text
			await self.send_json({"type":"hub.menu","message":wtexts["world_publish_prompt"],"actions":[
				{"type":"world.publish.set","world_id":world.id,"status":"private","label":label("private",wtexts["world_publish_private"])},
				{"type":"world.publish.set","world_id":world.id,"status":"public","label":label("public",wtexts["world_publish_public"])},
				{"type":"world.publish.set","world_id":world.id,"status":"restricted","label":label("restricted",wtexts["world_publish_restricted"])},
				{"type":"world.view","world_id":world.id,"label":wtexts["world_back_label"]},
			]})
			return

		if event=="world.publish.set":
			wtexts=get_worlds_texts_for_language(self.language)
			status=data.get("status")
			if status not in ("private","public","restricted"):
				return
			world=await self.db_set_world_publish(data.get("world_id"),status)
			if world is None:
				await self.send_json({"type":"hub.history","message":wtexts["world_not_found"]})
				return
			await self.send_json({"type":"hub.history","message":wtexts["world_published_updated"].format(nome=world.nome,status=wtexts[f"world_publish_{status}"])})
			await self.send_world_view(world.id)
			return

		if event=="world.export.open":
			wtexts=get_worlds_texts_for_language(self.language)
			world=await self.db_get_world(data.get("world_id"))
			if world is None:
				await self.send_json({"type":"hub.history","message":wtexts["world_not_found"]})
				return
			actions=self.build_export_actions("world",world.id,wtexts)
			actions.append({"type":"world.view","world_id":world.id,"label":wtexts["world_back_label"]})
			await self.send_json({"type":"hub.menu","actions":actions})
			return

		if event=="world.list":
			await self.send_world_list()
			return

		if event=="world.create":
			wtexts=get_worlds_texts_for_language(self.language)
			self.form_context={"type":"world","id":None}
			await self.send_json({"type":"hub.form",**self.build_world_form(wtexts,{})})
			return

		if event=="world.view":
			await self.send_world_view(data.get("world_id"))
			return

		if event=="world.edit.open":
			wtexts=get_worlds_texts_for_language(self.language)
			world=await self.db_get_world(data.get("world_id"))
			if world is None:
				await self.send_json({"type":"hub.history","message":wtexts["world_not_found"]})
				return
			self.form_context={"type":"world","id":world.id}
			await self.send_json({"type":"hub.form",**self.build_world_form(wtexts,{
				"id":world.id,"nome":world.nome,"desc":world.desc,"historia":world.historia,
				"usa_linhagem_divina":world.usa_linhagem_divina,"max_deuses_linhagem":world.max_deuses_linhagem,
				"moeda_nome":world.moeda_nome,
			})})
			return

		if event=="world.form.submit":
			await self.handle_world_form_submit(data.get("fields",{}))
			return

		if event=="world.delete.confirm":
			wtexts=get_worlds_texts_for_language(self.language)
			world=await self.db_get_world(data.get("world_id"))
			if world is None:
				await self.send_json({"type":"hub.history","message":wtexts["world_not_found"]})
				return
			await self.send_json({"type":"hub.menu","message":wtexts["world_delete_confirm_prompt"].format(nome=world.nome),"actions":[
				{"type":"world.delete","world_id":world.id,"label":wtexts["world_delete_confirm_yes"]},
				{"type":"world.view","world_id":world.id,"label":wtexts["world_delete_cancel"]},
			]})
			return

		if event=="world.delete":
			wtexts=get_worlds_texts_for_language(self.language)
			nome=await self.db_delete_world(data.get("world_id"))
			if nome is None:
				await self.send_json({"type":"hub.history","message":wtexts["world_not_found"]})
			else:
				await self.send_json({"type":"hub.history","message":wtexts["world_deleted"].format(nome=nome)})
			await self.send_world_list()
			return

		if event=="world.deities.open":
			await self.send_deities_list(data.get("world_id"))
			return

		if event=="deity.create":
			world_id=data.get("world_id")
			dtexts=get_deities_texts_for_language(self.language)
			self.form_context={"type":"deity","world_id":world_id,"id":None}
			await self.send_json({"type":"hub.form",**self.build_deity_form(dtexts,{"world_id":world_id})})
			return

		if event=="deity.view":
			await self.send_deity_view(data.get("deity_id"))
			return

		if event=="deity.edit.open":
			dtexts=get_deities_texts_for_language(self.language)
			deity_data=await self.db_get_deity_for_edit(data.get("deity_id"))
			if deity_data is None:
				await self.send_json({"type":"hub.history","message":dtexts["deity_not_found"]})
				return
			self.form_context={"type":"deity","world_id":deity_data["world_id"],"id":deity_data["id"]}
			await self.send_json({"type":"hub.form",**self.build_deity_form(dtexts,deity_data)})
			return

		if event=="deity.form.submit":
			await self.handle_deity_form_submit(data.get("fields",{}))
			return

		if event=="deity.delete.confirm":
			dtexts=get_deities_texts_for_language(self.language)
			deity=await self.db_get_deity_basic(data.get("deity_id"))
			if deity is None:
				await self.send_json({"type":"hub.history","message":dtexts["deity_not_found"]})
				return
			await self.send_json({"type":"hub.menu","message":dtexts["deity_delete_confirm_prompt"].format(nome=deity["nome"]),"actions":[
				{"type":"deity.delete","deity_id":deity["id"],"label":dtexts["deity_delete_confirm_yes"]},
				{"type":"deity.view","deity_id":deity["id"],"label":dtexts["deity_delete_cancel"]},
			]})
			return

		if event=="deity.delete":
			dtexts=get_deities_texts_for_language(self.language)
			result=await self.db_delete_deity(data.get("deity_id"))
			if result is None:
				await self.send_json({"type":"hub.history","message":dtexts["deity_not_found"]})
				await self.send_world_list()
				return
			nome,world_id=result
			await self.send_json({"type":"hub.history","message":dtexts["deity_deleted"].format(nome=nome)})
			await self.send_deities_list(world_id)
			return

		if event=="deity.wizard.select":
			await self.handle_deity_wizard_select(data)
			return

		if event=="world.materias.open":
			await self.send_materias_list(data.get("world_id"))
			return

		if event=="materia.create":
			world_id=data.get("world_id")
			mtexts=get_materias_texts_for_language(self.language)
			self.form_context={"type":"materia","world_id":world_id,"id":None}
			await self.send_json({"type":"hub.form",**self.build_materia_form(mtexts,{"world_id":world_id})})
			return

		if event=="materia.view":
			await self.send_materia_view(data.get("materia_id"))
			return

		if event=="materia.edit.open":
			mtexts=get_materias_texts_for_language(self.language)
			materia_data=await self.db_get_materia_for_edit(data.get("materia_id"))
			if materia_data is None:
				await self.send_json({"type":"hub.history","message":mtexts["materia_not_found"]})
				return
			self.form_context={"type":"materia","world_id":materia_data["world_id"],"id":materia_data["id"]}
			await self.send_json({"type":"hub.form",**self.build_materia_form(mtexts,materia_data)})
			return

		if event=="materia.form.submit":
			await self.handle_materia_form_submit(data.get("fields",{}))
			return

		if event=="materia.delete.confirm":
			mtexts=get_materias_texts_for_language(self.language)
			materia=await self.db_get_materia_basic(data.get("materia_id"))
			if materia is None:
				await self.send_json({"type":"hub.history","message":mtexts["materia_not_found"]})
				return
			await self.send_json({"type":"hub.menu","message":mtexts["materia_delete_confirm_prompt"].format(nome=materia["nome"]),"actions":[
				{"type":"materia.delete","materia_id":materia["id"],"label":mtexts["materia_delete_confirm_yes"]},
				{"type":"materia.view","materia_id":materia["id"],"label":mtexts["materia_delete_cancel"]},
			]})
			return

		if event=="materia.delete":
			mtexts=get_materias_texts_for_language(self.language)
			result=await self.db_delete_materia(data.get("materia_id"))
			if result is None:
				await self.send_json({"type":"hub.history","message":mtexts["materia_not_found"]})
				await self.send_world_list()
				return
			nome,world_id=result
			await self.send_json({"type":"hub.history","message":mtexts["materia_deleted"].format(nome=nome)})
			await self.send_materias_list(world_id)
			return

		if event=="materia.export.open":
			mtexts=get_materias_texts_for_language(self.language)
			materia=await self.db_get_materia_basic(data.get("materia_id"))
			if materia is None:
				await self.send_json({"type":"hub.history","message":mtexts["materia_not_found"]})
				return
			actions=self.build_export_actions("materia",materia["id"],mtexts)
			actions.append({"type":"materia.view","materia_id":materia["id"],"label":mtexts["materia_back_label"]})
			await self.send_json({"type":"hub.menu","actions":actions})
			return

		if event=="materia.wizard.select":
			await self.handle_materia_wizard_select(data)
			return

		if event=="materia.wizard.cancel":
			world_id=(self.wizard or {}).get("data",{}).get("world_id")
			self.wizard=None
			if world_id:
				await self.send_materias_list(world_id)
			else:
				await self.send_world_list()
			return

		if event=="modulo.create":
			materia_id=data.get("materia_id")
			mtexts=get_materias_texts_for_language(self.language)
			self.form_context={"type":"modulo","materia_id":materia_id,"id":None}
			await self.send_json({"type":"hub.form",**self.build_modulo_form(mtexts,{"materia_id":materia_id})})
			return

		if event=="modulo.view":
			await self.send_modulo_view(data.get("modulo_id"))
			return

		if event=="modulo.edit.open":
			mtexts=get_materias_texts_for_language(self.language)
			modulo_data=await self.db_get_modulo_for_edit(data.get("modulo_id"))
			if modulo_data is None:
				await self.send_json({"type":"hub.history","message":mtexts["modulo_not_found"]})
				return
			self.form_context={"type":"modulo","materia_id":modulo_data["materia_id"],"id":modulo_data["id"]}
			await self.send_json({"type":"hub.form",**self.build_modulo_form(mtexts,modulo_data)})
			return

		if event=="modulo.form.submit":
			await self.handle_modulo_form_submit(data.get("fields",{}))
			return

		if event=="modulo.delete.confirm":
			mtexts=get_materias_texts_for_language(self.language)
			modulo=await self.db_get_modulo_basic(data.get("modulo_id"))
			if modulo is None:
				await self.send_json({"type":"hub.history","message":mtexts["modulo_not_found"]})
				return
			await self.send_json({"type":"hub.menu","message":mtexts["modulo_delete_confirm_prompt"].format(numero=modulo["numero"]),"actions":[
				{"type":"modulo.delete","modulo_id":modulo["id"],"label":mtexts["modulo_delete_confirm_yes"]},
				{"type":"modulo.view","modulo_id":modulo["id"],"label":mtexts["modulo_delete_cancel"]},
			]})
			return

		if event=="modulo.delete":
			mtexts=get_materias_texts_for_language(self.language)
			result=await self.db_delete_modulo(data.get("modulo_id"))
			if result is None:
				await self.send_json({"type":"hub.history","message":mtexts["modulo_not_found"]})
				return
			numero,materia_id=result
			await self.send_json({"type":"hub.history","message":mtexts["modulo_deleted"].format(numero=numero)})
			await self.send_materia_view(materia_id)
			return

		if event=="habilidade.create":
			modulo_id=data.get("modulo_id")
			mtexts=get_materias_texts_for_language(self.language)
			if await self.db_habilidade_count(modulo_id)>=3:
				await self.send_json({"type":"hub.history","message":mtexts["habilidade_max_reached"]})
				return
			self.form_context={"type":"habilidade","modulo_id":modulo_id,"id":None}
			await self.send_json({"type":"hub.form",**self.build_habilidade_form(mtexts,{"modulo_id":modulo_id})})
			return

		if event=="habilidade.view":
			await self.send_habilidade_view(data.get("habilidade_id"))
			return

		if event=="habilidade.edit.open":
			mtexts=get_materias_texts_for_language(self.language)
			hab_data=await self.db_get_habilidade_for_edit(data.get("habilidade_id"))
			if hab_data is None:
				await self.send_json({"type":"hub.history","message":mtexts["habilidade_not_found"]})
				return
			self.form_context={"type":"habilidade","modulo_id":hab_data["modulo_id"],"id":hab_data["id"]}
			await self.send_json({"type":"hub.form",**self.build_habilidade_form(mtexts,hab_data)})
			return

		if event=="habilidade.form.submit":
			await self.handle_habilidade_form_submit(data.get("fields",{}))
			return

		if event=="habilidade.delete.confirm":
			mtexts=get_materias_texts_for_language(self.language)
			hab=await self.db_get_habilidade_basic(data.get("habilidade_id"))
			if hab is None:
				await self.send_json({"type":"hub.history","message":mtexts["habilidade_not_found"]})
				return
			await self.send_json({"type":"hub.menu","message":mtexts["habilidade_delete_confirm_prompt"].format(nome=hab["nome"]),"actions":[
				{"type":"habilidade.delete","habilidade_id":hab["id"],"label":mtexts["habilidade_delete_confirm_yes"]},
				{"type":"habilidade.view","habilidade_id":hab["id"],"label":mtexts["habilidade_delete_cancel"]},
			]})
			return

		if event=="habilidade.delete":
			mtexts=get_materias_texts_for_language(self.language)
			result=await self.db_delete_habilidade(data.get("habilidade_id"))
			if result is None:
				await self.send_json({"type":"hub.history","message":mtexts["habilidade_not_found"]})
				return
			nome,modulo_id=result
			await self.send_json({"type":"hub.history","message":mtexts["habilidade_deleted"].format(nome=nome)})
			await self.send_modulo_view(modulo_id)
			return

		if event=="world.items.open":
			await self.send_items_list(data.get("world_id"))
			return

		if event=="item.create":
			world_id=data.get("world_id")
			itexts=get_items_texts_for_language(self.language)
			deities=await self.db_list_deities(world_id)
			if not deities:
				await self.send_json({"type":"hub.history","message":itexts["item_no_deities"]})
				return
			self.form_context={"type":"item","world_id":world_id,"id":None}
			await self.send_json({"type":"hub.form",**self.build_item_form(itexts,{"world_id":world_id},deities)})
			return

		if event=="item.view":
			await self.send_item_view(data.get("item_id"))
			return

		if event=="item.edit.open":
			itexts=get_items_texts_for_language(self.language)
			item_data=await self.db_get_item_for_edit(data.get("item_id"))
			if item_data is None:
				await self.send_json({"type":"hub.history","message":itexts["item_not_found"]})
				return
			deities=await self.db_list_deities(item_data["world_id"])
			self.form_context={"type":"item","world_id":item_data["world_id"],"id":item_data["id"]}
			await self.send_json({"type":"hub.form",**self.build_item_form(itexts,item_data,deities)})
			return

		if event=="item.form.submit":
			await self.handle_item_form_submit(data.get("fields",{}))
			return

		if event=="item.delete.confirm":
			itexts=get_items_texts_for_language(self.language)
			item=await self.db_get_item_basic(data.get("item_id"))
			if item is None:
				await self.send_json({"type":"hub.history","message":itexts["item_not_found"]})
				return
			await self.send_json({"type":"hub.menu","message":itexts["item_delete_confirm_prompt"].format(nome=item["nome"]),"actions":[
				{"type":"item.delete","item_id":item["id"],"label":itexts["item_delete_confirm_yes"]},
				{"type":"item.view","item_id":item["id"],"label":itexts["item_delete_cancel"]},
			]})
			return

		if event=="item.delete":
			itexts=get_items_texts_for_language(self.language)
			result=await self.db_delete_item(data.get("item_id"))
			if result is None:
				await self.send_json({"type":"hub.history","message":itexts["item_not_found"]})
				return
			nome,world_id=result
			await self.send_json({"type":"hub.history","message":itexts["item_deleted"].format(nome=nome)})
			await self.send_items_list(world_id)
			return

		if event=="deity.wizard.cancel":
			world_id=(self.wizard or {}).get("data",{}).get("world_id")
			self.wizard=None
			if world_id:
				await self.send_deities_list(world_id)
			else:
				await self.send_world_list()
			return

		await self.send_error_json("hub_unknown_action")

	async def send_world_list(self):
		wtexts=get_worlds_texts_for_language(self.language)
		worlds=await self.db_list_worlds()
		if not worlds:
			await self.send_json({"type":"hub.history","message":wtexts["world_list_empty"]})
		actions=[{"type":"world.view","world_id":w.id,"label":w.nome} for w in worlds]
		actions.append({"type":"world.create","label":wtexts["world_create_label"]})
		actions.append({"type":"world.open","label":wtexts["world_back_label"]})
		await self.send_json({"type":"hub.menu","actions":actions})

	async def send_world_view(self, world_id):
		wtexts=get_worlds_texts_for_language(self.language)
		world=await self.db_get_world(world_id)
		if world is None:
			await self.send_json({"type":"hub.history","message":wtexts["world_not_found"]})
			return
		yes=wtexts["world_yes"]
		no=wtexts["world_no"]
		lines=[
			wtexts["world_view_nome"].format(nome=world.nome),
			wtexts["world_view_desc"].format(desc=world.desc or "-"),
			wtexts["world_view_historia"].format(historia=world.historia or "-"),
			wtexts["world_view_rpg_padrao"].format(valor=yes if world.usa_linhagem_divina else no),
		]
		if world.usa_linhagem_divina:
			lines.append(wtexts["world_view_max_deuses"].format(valor=world.max_deuses_linhagem))
		lines.append(wtexts["world_view_moeda"].format(valor=world.moeda_label()))
		for line in lines:
			await self.send_json({"type":"hub.history","message":line})
		actions=[{"type":"world.edit.open","world_id":world.id,"label":wtexts["world_edit_label"]}]
		if world.usa_linhagem_divina:
			dtexts=get_deities_texts_for_language(self.language)
			actions.append({"type":"world.deities.open","world_id":world.id,"label":dtexts["deities_menu_label"]})
		mtexts=get_materias_texts_for_language(self.language)
		actions.append({"type":"world.materias.open","world_id":world.id,"label":mtexts["materias_menu_label"]})
		itexts=get_items_texts_for_language(self.language)
		actions.append({"type":"world.items.open","world_id":world.id,"label":itexts["items_menu_label"]})
		actions.append({"type":"world.publish.open","world_id":world.id,"label":wtexts["world_publish_label"].format(status=wtexts[f"world_publish_{world.publish_status}"])})
		actions.append({"type":"world.export.open","world_id":world.id,"label":wtexts["export_label"]})
		actions.append({"type":"world.delete.confirm","world_id":world.id,"label":wtexts["world_delete_label"]})
		actions.append({"type":"world.list","label":wtexts["world_back_label"]})
		await self.send_json({"type":"hub.menu","actions":actions})

	async def send_world_public_view(self, world_id):
		wtexts=get_worlds_texts_for_language(self.language)
		world=await self.db_get_published_world(world_id)
		if world is None:
			await self.send_json({"type":"hub.history","message":wtexts["world_not_found"]})
			return
		yes=wtexts["world_yes"]
		no=wtexts["world_no"]
		lines=[
			wtexts["world_owner_suffix"].format(nome=world.nome,owner=world.owner.username),
			wtexts["world_view_desc"].format(desc=world.desc or "-"),
			wtexts["world_view_historia"].format(historia=world.historia or "-"),
			wtexts["world_view_rpg_padrao"].format(valor=yes if world.usa_linhagem_divina else no),
		]
		if world.usa_linhagem_divina:
			lines.append(wtexts["world_view_max_deuses"].format(valor=world.max_deuses_linhagem))
		lines.append(wtexts["world_view_moeda"].format(valor=world.moeda_label()))
		for line in lines:
			await self.send_json({"type":"hub.history","message":line})
		actions=[]
		if world.publish_status=="public":
			actions.append({"type":"world.fork","world_id":world.id,"label":wtexts["world_fork_label"]})
		actions.append({"type":"world.browse_published","label":wtexts["world_back_label"]})
		await self.send_json({"type":"hub.menu","actions":actions})

	async def send_deities_list(self, world_id):
		dtexts=get_deities_texts_for_language(self.language)
		deities=await self.db_list_deities(world_id)
		if not deities:
			await self.send_json({"type":"hub.history","message":dtexts["deities_list_empty"]})
		actions=[{"type":"deity.view","deity_id":d.id,"label":d.nome} for d in deities]
		actions.append({"type":"deity.create","world_id":world_id,"label":dtexts["deity_create_label"]})
		actions.append({"type":"world.view","world_id":world_id,"label":dtexts["deity_back_label"]})
		await self.send_json({"type":"hub.menu","actions":actions})

	async def send_deity_view(self, deity_id):
		dtexts=get_deities_texts_for_language(self.language)
		deity=await self.db_get_deity_view(deity_id)
		if deity is None:
			await self.send_json({"type":"hub.history","message":dtexts["deity_not_found"]})
			return
		lines=[
			dtexts["deity_view_nome"].format(nome=deity["nome"]),
			dtexts["deity_view_dominio"].format(valor=deity["dominio"]),
			dtexts["deity_view_sexo"].format(valor=dtexts.get(f"deity_sexo_{deity['sexo']}",deity["sexo"] or "-")),
			dtexts["deity_view_desc_fisica"].format(valor=deity["desc_fisica"] or "-"),
		]
		if deity["pais_nomes"]:
			lines.append(dtexts["deity_view_pais"].format(valor=", ".join(deity["pais_nomes"])))
		else:
			lines.append(dtexts["deity_view_pais_empty"])
		lines.append(dtexts["deity_view_medo"].format(valor=deity["medo"] or "-"))
		lines.append(dtexts["deity_view_vantagens"].format(valor=deity["vantagens"] or "-"))
		for line in lines:
			await self.send_json({"type":"hub.history","message":line})
		await self.send_json({"type":"hub.menu","actions":[
			{"type":"deity.edit.open","deity_id":deity["id"],"label":dtexts["deity_edit_label"]},
			{"type":"deity.delete.confirm","deity_id":deity["id"],"label":dtexts["deity_delete_label"]},
			{"type":"world.deities.open","world_id":deity["world_id"],"label":dtexts["deity_back_label"]},
		]})

	async def send_deity_pais_menu(self):
		dtexts=get_deities_texts_for_language(self.language)
		w=self.wizard
		pais_names=await self.db_get_deity_names(w["data"]["pais_ids"])
		actions=[{"type":"deity.wizard.select","value":f"remove_pai:{pid}","label":dtexts["deity_pais_remove_label"].format(nome=name)} for pid,name in pais_names]
		if len(w["data"]["pais_ids"])<2:
			actions.append({"type":"deity.wizard.select","value":"add_pai","label":dtexts["deity_pais_add_label"]})
		actions.append({"type":"deity.wizard.select","value":"continue","label":dtexts["deity_pais_continue_label"]})
		await self.send_json({"type":"hub.menu","message":dtexts["deity_pais_menu_prompt"],"actions":actions})

	def build_deity_form(self, dtexts, data):
		is_edit=bool(data.get("id"))
		return {
			"title": dtexts["deity_edit_label"] if is_edit else dtexts["deity_create_label"],
			"action": "deity.form.submit",
			"submit_label": dtexts["deity_save_label"],
			"cancel_action": "world.deities.open",
			"cancel_data": {"world_id": data.get("world_id")},
			"cancel_label": dtexts["deity_back_label"],
			"fields": [
				{"name":"nome","type":"text","label":dtexts["deity_name_prompt"],"required":True,"value":data.get("nome","")},
				{"name":"dominio","type":"text","label":dtexts["deity_dominio_prompt"],"required":True,"value":data.get("dominio","")},
				{"name":"sexo","type":"select","label":dtexts["deity_sexo_prompt"],"value":data.get("sexo",""),"options":[
					{"value":"masculino","label":dtexts["deity_sexo_masculino"]},
					{"value":"feminino","label":dtexts["deity_sexo_feminino"]},
				]},
				{"name":"desc_fisica","type":"textarea","label":dtexts["deity_desc_fisica_prompt"],"value":data.get("desc_fisica","")},
				{"name":"medo","type":"text","label":dtexts["deity_medo_prompt"],"value":data.get("medo","")},
				{"name":"vantagens","type":"text","label":dtexts["deity_vantagens_prompt"],"value":data.get("vantagens","")},
			],
		}

	async def handle_deity_form_submit(self, fields):
		dtexts=get_deities_texts_for_language(self.language)
		ctx=self.form_context
		if not ctx or ctx.get("type")!="deity":
			return
		world_id=ctx.get("world_id")
		deity_id=ctx.get("id")
		nome=(fields.get("nome") or "").strip()
		dominio=(fields.get("dominio") or "").strip()
		if not nome or not dominio:
			self.form_context=ctx
			await self.send_json({"type":"hub.form","message":dtexts["deity_name_invalid"] if not nome else dtexts["deity_dominio_invalid"],**self.build_deity_form(dtexts,{**fields,"world_id":world_id,"id":deity_id})})
			return
		pais_ids=[]
		if deity_id:
			existing=await self.db_get_deity_for_edit(deity_id)
			if existing:
				pais_ids=existing.get("pais_ids",[])
		self.form_context=None
		self.wizard={"type":"deity","step":"pais_menu","data":{
			"world_id":world_id,"id":deity_id,"nome":nome,"dominio":dominio,
			"sexo":fields.get("sexo",""),"desc_fisica":(fields.get("desc_fisica") or "").strip(),
			"medo":(fields.get("medo") or "").strip(),"vantagens":(fields.get("vantagens") or "").strip(),
			"pais_ids":pais_ids,
		}}
		await self.send_deity_pais_menu()

	async def handle_deity_wizard_select(self, data):
		if not self.wizard or self.wizard.get("type")!="deity":
			return
		w=self.wizard
		dtexts=get_deities_texts_for_language(self.language)
		if w["step"]=="pais_menu":
			value=data.get("value") or ""
			if value.startswith("remove_pai:"):
				pid=int(value.split(":")[1])
				w["data"]["pais_ids"]=[p for p in w["data"]["pais_ids"] if p!=pid]
				await self.send_deity_pais_menu()
				return
			if value=="add_pai":
				candidates=await self.db_list_deity_candidates(w["data"]["world_id"],w["data"].get("id"),w["data"]["pais_ids"])
				if not candidates:
					await self.send_json({"type":"hub.history","message":dtexts["deity_pais_select_empty"]})
					await self.send_deity_pais_menu()
					return
				actions=[{"type":"deity.wizard.select","value":f"pick_pai:{c.id}","label":c.nome} for c in candidates]
				await self.send_json({"type":"hub.menu","message":dtexts["deity_pais_select_prompt"],"actions":actions})
				return
			if value.startswith("pick_pai:"):
				pid=int(value.split(":")[1])
				if pid not in w["data"]["pais_ids"] and len(w["data"]["pais_ids"])<2:
					w["data"]["pais_ids"].append(pid)
				await self.send_deity_pais_menu()
				return
			if value=="continue":
				deity_id=w["data"].get("id")
				self.wizard=None
				if deity_id:
					deity=await self.db_update_deity(deity_id, w["data"])
					await self.send_json({"type":"hub.history","message":dtexts["deity_updated"].format(nome=deity.nome)})
				else:
					deity=await self.db_create_deity(w["data"])
					await self.send_json({"type":"hub.history","message":dtexts["deity_created"].format(nome=deity.nome)})
				await self.send_deities_list(deity.world_id)
				return
			return

	async def send_materias_list(self, world_id):
		mtexts=get_materias_texts_for_language(self.language)
		materias=await self.db_list_materias(world_id)
		if not materias:
			await self.send_json({"type":"hub.history","message":mtexts["materias_list_empty"]})
		actions=[{"type":"materia.view","materia_id":m.id,"label":m.nome} for m in materias]
		actions.append({"type":"materia.create","world_id":world_id,"label":mtexts["materia_create_label"]})
		actions.append({"type":"world.view","world_id":world_id,"label":mtexts["materia_back_label"]})
		await self.send_json({"type":"hub.menu","actions":actions})

	async def send_materia_view(self, materia_id):
		mtexts=get_materias_texts_for_language(self.language)
		materia=await self.db_get_materia_view(materia_id)
		if materia is None:
			await self.send_json({"type":"hub.history","message":mtexts["materia_not_found"]})
			return
		lines=[
			mtexts["materia_view_nome"].format(nome=materia["nome"]),
			mtexts["materia_view_desc"].format(valor=materia["desc"]),
			mtexts["materia_view_deuses"].format(valor=", ".join(materia["deuses_nomes"]) or "-"),
		]
		for line in lines:
			await self.send_json({"type":"hub.history","message":line})
		if not materia["modulos"]:
			await self.send_json({"type":"hub.history","message":mtexts["modulo_list_empty"]})
		actions=[{"type":"modulo.view","modulo_id":m["id"],"label":mtexts["modulo_label"].format(numero=m["numero"])} for m in materia["modulos"]]
		actions.append({"type":"modulo.create","materia_id":materia["id"],"label":mtexts["modulo_create_label"]})
		actions.append({"type":"materia.edit.open","materia_id":materia["id"],"label":mtexts["materia_edit_label"]})
		actions.append({"type":"materia.delete.confirm","materia_id":materia["id"],"label":mtexts["materia_delete_label"]})
		actions.append({"type":"materia.export.open","materia_id":materia["id"],"label":mtexts["export_label"]})
		actions.append({"type":"world.materias.open","world_id":materia["world_id"],"label":mtexts["materia_back_label"]})
		await self.send_json({"type":"hub.menu","actions":actions})

	async def send_materia_deuses_menu(self):
		mtexts=get_materias_texts_for_language(self.language)
		w=self.wizard
		names=await self.db_get_deity_names_for_world(w["data"]["world_id"],w["data"]["deuses_ids"])
		actions=[{"type":"materia.wizard.select","value":f"remove_deus:{did}","label":mtexts["materia_deuses_remove_label"].format(nome=nome)} for did,nome in names]
		actions.append({"type":"materia.wizard.select","value":"add_deus","label":mtexts["materia_deuses_add_label"]})
		actions.append({"type":"materia.wizard.select","value":"continue","label":mtexts["materia_deuses_continue_label"]})
		await self.send_json({"type":"hub.menu","message":mtexts["materia_deuses_menu_prompt"],"actions":actions})

	async def handle_materia_wizard_select(self, data):
		if not self.wizard or self.wizard.get("type")!="materia":
			return
		w=self.wizard
		mtexts=get_materias_texts_for_language(self.language)
		if w["step"]=="deuses_menu":
			value=data.get("value") or ""
			if value.startswith("remove_deus:"):
				did=int(value.split(":")[1])
				w["data"]["deuses_ids"]=[d for d in w["data"]["deuses_ids"] if d!=did]
				await self.send_materia_deuses_menu()
				return
			if value=="add_deus":
				candidates=await self.db_list_deity_candidates(w["data"]["world_id"],None,w["data"]["deuses_ids"])
				if not candidates:
					await self.send_json({"type":"hub.history","message":mtexts["materia_deuses_select_empty"]})
					await self.send_materia_deuses_menu()
					return
				actions=[{"type":"materia.wizard.select","value":f"pick_deus:{c.id}","label":c.nome} for c in candidates]
				await self.send_json({"type":"hub.menu","message":mtexts["materia_deuses_select_prompt"],"actions":actions})
				return
			if value.startswith("pick_deus:"):
				did=int(value.split(":")[1])
				if did not in w["data"]["deuses_ids"]:
					w["data"]["deuses_ids"].append(did)
				await self.send_materia_deuses_menu()
				return
			if value=="continue":
				if not w["data"]["deuses_ids"]:
					await self.send_json({"type":"hub.history","message":mtexts["materia_deuses_required"]})
					await self.send_materia_deuses_menu()
					return
				materia_id=w["data"].get("id")
				self.wizard=None
				if materia_id:
					materia=await self.db_update_materia(materia_id, w["data"])
					await self.send_json({"type":"hub.history","message":mtexts["materia_updated"].format(nome=materia.nome)})
				else:
					materia=await self.db_create_materia(w["data"])
					await self.send_json({"type":"hub.history","message":mtexts["materia_created"].format(nome=materia.nome)})
				await self.send_materia_view(materia.id)
				return
			return

	def build_materia_form(self, mtexts, data):
		is_edit=bool(data.get("id"))
		return {
			"title": mtexts["materia_edit_label"] if is_edit else mtexts["materia_create_label"],
			"action": "materia.form.submit",
			"submit_label": mtexts["materia_save_label"],
			"cancel_action": "world.materias.open",
			"cancel_data": {"world_id": data.get("world_id")},
			"cancel_label": mtexts["materia_back_label"],
			"fields": [
				{"name":"nome","type":"text","label":mtexts["materia_name_prompt"],"required":True,"value":data.get("nome","")},
				{"name":"desc","type":"textarea","label":mtexts["materia_desc_prompt"],"required":True,"value":data.get("desc","")},
			],
		}

	async def handle_materia_form_submit(self, fields):
		mtexts=get_materias_texts_for_language(self.language)
		ctx=self.form_context
		if not ctx or ctx.get("type")!="materia":
			return
		world_id=ctx.get("world_id")
		materia_id=ctx.get("id")
		nome=(fields.get("nome") or "").strip()
		desc=(fields.get("desc") or "").strip()
		if not nome or not desc:
			self.form_context=ctx
			await self.send_json({"type":"hub.form","message":mtexts["materia_name_invalid"] if not nome else mtexts["materia_desc_invalid"],**self.build_materia_form(mtexts,{**fields,"world_id":world_id,"id":materia_id})})
			return
		deuses_ids=[]
		if materia_id:
			existing=await self.db_get_materia_for_edit(materia_id)
			if existing:
				deuses_ids=existing.get("deuses_ids",[])
		self.form_context=None
		self.wizard={"type":"materia","step":"deuses_menu","data":{
			"world_id":world_id,"id":materia_id,"nome":nome,"desc":desc,"deuses_ids":deuses_ids,
		}}
		await self.send_materia_deuses_menu()

	async def send_modulo_view(self, modulo_id):
		mtexts=get_materias_texts_for_language(self.language)
		modulo=await self.db_get_modulo_view(modulo_id)
		if modulo is None:
			await self.send_json({"type":"hub.history","message":mtexts["modulo_not_found"]})
			return
		await self.send_json({"type":"hub.history","message":mtexts["modulo_label"].format(numero=modulo["numero"])})
		await self.send_json({"type":"hub.history","message":mtexts["modulo_view_desc"].format(valor=modulo["desc"] or "-")})
		if not modulo["habilidades"]:
			await self.send_json({"type":"hub.history","message":mtexts["habilidade_list_empty"]})
		actions=[{"type":"habilidade.view","habilidade_id":h["id"],"label":h["nome"]} for h in modulo["habilidades"]]
		actions.append({"type":"habilidade.create","modulo_id":modulo["id"],"label":mtexts["habilidade_create_label"]})
		actions.append({"type":"modulo.edit.open","modulo_id":modulo["id"],"label":mtexts["modulo_edit_label"]})
		actions.append({"type":"modulo.delete.confirm","modulo_id":modulo["id"],"label":mtexts["modulo_delete_label"]})
		actions.append({"type":"materia.view","materia_id":modulo["materia_id"],"label":mtexts["materia_back_label"]})
		await self.send_json({"type":"hub.menu","actions":actions})

	def build_modulo_form(self, mtexts, data):
		is_edit=bool(data.get("id"))
		return {
			"title": mtexts["modulo_edit_label"] if is_edit else mtexts["modulo_create_label"],
			"action": "modulo.form.submit",
			"submit_label": mtexts["materia_save_label"],
			"cancel_action": "materia.view",
			"cancel_data": {"materia_id": data.get("materia_id")},
			"cancel_label": mtexts["materia_back_label"],
			"fields": [
				{"name":"desc","type":"textarea","label":mtexts["modulo_desc_prompt"],"value":data.get("desc","")},
			],
		}

	async def handle_modulo_form_submit(self, fields):
		mtexts=get_materias_texts_for_language(self.language)
		ctx=self.form_context
		if not ctx or ctx.get("type")!="modulo":
			return
		materia_id=ctx.get("materia_id")
		modulo_id=ctx.get("id")
		data={"materia_id":materia_id,"desc":(fields.get("desc") or "").strip()}
		self.form_context=None
		if modulo_id:
			modulo=await self.db_update_modulo(modulo_id, data)
			await self.send_json({"type":"hub.history","message":mtexts["modulo_updated"].format(numero=modulo.numero)})
			await self.send_modulo_view(modulo.id)
		else:
			modulo=await self.db_create_modulo(data)
			await self.send_json({"type":"hub.history","message":mtexts["modulo_created"].format(numero=modulo.numero)})
			await self.send_modulo_view(modulo.id)

	async def send_habilidade_view(self, habilidade_id):
		mtexts=get_materias_texts_for_language(self.language)
		hab=await self.db_get_habilidade_view(habilidade_id)
		if hab is None:
			await self.send_json({"type":"hub.history","message":mtexts["habilidade_not_found"]})
			return
		lines=[
			mtexts["habilidade_view_nome"].format(nome=hab["nome"]),
			mtexts["habilidade_view_tipo"].format(valor=mtexts[f"habilidade_tipo_{hab['tipo']}"]),
			mtexts["habilidade_view_desc"].format(valor=hab["descricao"] or "-"),
			mtexts["habilidade_view_vantagem"].format(valor=hab["vantagem"] or "-"),
		]
		for line in lines:
			await self.send_json({"type":"hub.history","message":line})
		await self.send_json({"type":"hub.menu","actions":[
			{"type":"habilidade.edit.open","habilidade_id":hab["id"],"label":mtexts["habilidade_edit_label"]},
			{"type":"habilidade.delete.confirm","habilidade_id":hab["id"],"label":mtexts["habilidade_delete_label"]},
			{"type":"modulo.view","modulo_id":hab["modulo_id"],"label":mtexts["materia_back_label"]},
		]})

	def build_habilidade_form(self, mtexts, data):
		is_edit=bool(data.get("id"))
		return {
			"title": mtexts["habilidade_edit_label"] if is_edit else mtexts["habilidade_create_label"],
			"action": "habilidade.form.submit",
			"submit_label": mtexts["habilidade_save_label"],
			"cancel_action": "modulo.view",
			"cancel_data": {"modulo_id": data.get("modulo_id")},
			"cancel_label": mtexts["materia_back_label"],
			"fields": [
				{"name":"nome","type":"text","label":mtexts["habilidade_name_prompt"],"required":True,"value":data.get("nome","")},
				{"name":"descricao","type":"textarea","label":mtexts["habilidade_desc_prompt"],"value":data.get("descricao","")},
				{"name":"tipo","type":"select","label":mtexts["habilidade_tipo_prompt"],"value":data.get("tipo","habilidade"),"options":[
					{"value":"magia","label":mtexts["habilidade_tipo_magia"]},
					{"value":"habilidade","label":mtexts["habilidade_tipo_habilidade"]},
				]},
				{"name":"vantagem","type":"text","label":mtexts["habilidade_vantagem_prompt"],"value":data.get("vantagem","")},
			],
		}

	async def handle_habilidade_form_submit(self, fields):
		mtexts=get_materias_texts_for_language(self.language)
		ctx=self.form_context
		if not ctx or ctx.get("type")!="habilidade":
			return
		modulo_id=ctx.get("modulo_id")
		hab_id=ctx.get("id")
		nome=(fields.get("nome") or "").strip()
		if not nome:
			self.form_context=ctx
			await self.send_json({"type":"hub.form","message":mtexts["habilidade_name_invalid"],**self.build_habilidade_form(mtexts,{**fields,"modulo_id":modulo_id,"id":hab_id})})
			return
		data={
			"modulo_id":modulo_id,"nome":nome,
			"descricao":(fields.get("descricao") or "").strip(),
			"tipo":fields.get("tipo") if fields.get("tipo") in ("magia","habilidade") else "habilidade",
			"vantagem":(fields.get("vantagem") or "").strip(),
		}
		self.form_context=None
		if hab_id:
			hab=await self.db_update_habilidade(hab_id, data)
			await self.send_json({"type":"hub.history","message":mtexts["habilidade_updated"].format(nome=hab.nome)})
		else:
			hab=await self.db_create_habilidade(data)
			if hab is None:
				await self.send_json({"type":"hub.history","message":mtexts["habilidade_max_reached"]})
				await self.send_modulo_view(modulo_id)
				return
			await self.send_json({"type":"hub.history","message":mtexts["habilidade_created"].format(nome=hab.nome)})
		await self.send_modulo_view(hab.modulo_id)

	async def send_items_list(self, world_id):
		itexts=get_items_texts_for_language(self.language)
		items=await self.db_list_items(world_id)
		if not items:
			await self.send_json({"type":"hub.history","message":itexts["items_list_empty"]})
		actions=[{"type":"item.view","item_id":i.id,"label":i.nome} for i in items]
		actions.append({"type":"item.create","world_id":world_id,"label":itexts["item_create_label"]})
		actions.append({"type":"world.view","world_id":world_id,"label":itexts["item_back_label"]})
		await self.send_json({"type":"hub.menu","actions":actions})

	async def send_item_view(self, item_id):
		itexts=get_items_texts_for_language(self.language)
		item=await self.db_get_item_view(item_id)
		if item is None:
			await self.send_json({"type":"hub.history","message":itexts["item_not_found"]})
			return
		lines=[
			itexts["item_view_nome"].format(nome=item["nome"]),
			itexts["item_view_deus"].format(valor=item["deus_nome"]),
			itexts["item_view_desc_fisica"].format(valor=item["desc_fisica"] or "-"),
			itexts["item_view_efeitos"].format(valor=item["efeitos"] or "-"),
		]
		for line in lines:
			await self.send_json({"type":"hub.history","message":line})
		await self.send_json({"type":"hub.menu","actions":[
			{"type":"item.edit.open","item_id":item["id"],"label":itexts["item_edit_label"]},
			{"type":"item.delete.confirm","item_id":item["id"],"label":itexts["item_delete_label"]},
			{"type":"world.items.open","world_id":item["world_id"],"label":itexts["item_back_label"]},
		]})

	def build_item_form(self, itexts, data, deities):
		is_edit=bool(data.get("id"))
		return {
			"title": itexts["item_edit_label"] if is_edit else itexts["item_create_label"],
			"action": "item.form.submit",
			"submit_label": itexts["item_save_label"],
			"cancel_action": "world.items.open",
			"cancel_data": {"world_id": data.get("world_id")},
			"cancel_label": itexts["item_back_label"],
			"fields": [
				{"name":"nome","type":"text","label":itexts["item_name_prompt"],"required":True,"value":data.get("nome","")},
				{"name":"deus_id","type":"select","label":itexts["item_deus_prompt"],"required":True,"value":str(data.get("deus_id") or (deities[0].id if deities else "")),"options":[
					{"value":str(d.id),"label":d.nome} for d in deities
				]},
				{"name":"desc_fisica","type":"textarea","label":itexts["item_desc_fisica_prompt"],"value":data.get("desc_fisica","")},
				{"name":"efeitos","type":"textarea","label":itexts["item_efeitos_prompt"],"value":data.get("efeitos","")},
			],
		}

	async def handle_item_form_submit(self, fields):
		itexts=get_items_texts_for_language(self.language)
		ctx=self.form_context
		if not ctx or ctx.get("type")!="item":
			return
		world_id=ctx.get("world_id")
		item_id=ctx.get("id")
		nome=(fields.get("nome") or "").strip()
		if not nome:
			self.form_context=ctx
			deities=await self.db_list_deities(world_id)
			await self.send_json({"type":"hub.form","message":itexts["item_name_invalid"],**self.build_item_form(itexts,{**fields,"world_id":world_id,"id":item_id},deities)})
			return
		data={
			"world_id":world_id,"nome":nome,
			"deus_id":int(fields["deus_id"]) if fields.get("deus_id") else None,
			"desc_fisica":(fields.get("desc_fisica") or "").strip(),
			"efeitos":(fields.get("efeitos") or "").strip(),
		}
		self.form_context=None
		if item_id:
			item=await self.db_update_item(item_id, data)
			await self.send_json({"type":"hub.history","message":itexts["item_updated"].format(nome=item.nome)})
		else:
			item=await self.db_create_item(data)
			await self.send_json({"type":"hub.history","message":itexts["item_created"].format(nome=item.nome)})
		await self.send_items_list(item.world_id)

	def build_world_form(self, wtexts, data):
		is_edit=bool(data.get("id"))
		usa_linhagem=data.get("usa_linhagem_divina", True)
		if isinstance(usa_linhagem, str):
			usa_linhagem=usa_linhagem=="sim"
		return {
			"title": wtexts["world_edit_label"] if is_edit else wtexts["world_create_label"],
			"action": "world.form.submit",
			"submit_label": wtexts["world_save_label"],
			"cancel_action": "world.list",
			"cancel_label": wtexts["world_back_label"],
			"fields": [
				{"name":"nome","type":"text","label":wtexts["world_name_prompt"],"required":True,"value":data.get("nome","")},
				{"name":"desc","type":"textarea","label":wtexts["world_desc_prompt"],"value":data.get("desc","")},
				{"name":"historia","type":"textarea","label":wtexts["world_historia_prompt"],"value":data.get("historia","")},
				{"name":"usa_linhagem_divina","type":"select","label":wtexts["world_rpg_padrao_prompt"],"value":"sim" if usa_linhagem else "nao","options":[
					{"value":"sim","label":wtexts["world_rpg_padrao_yes"]},
					{"value":"nao","label":wtexts["world_rpg_padrao_no"]},
				]},
				{"name":"max_deuses_linhagem","type":"number","label":wtexts["world_max_deuses_prompt"],"min":1,"value":data.get("max_deuses_linhagem",1),"conditional":{"field":"usa_linhagem_divina","equals":"sim"},"required":True},
				{"name":"moeda_nome","type":"text","label":wtexts["world_moeda_prompt"],"value":data.get("moeda_nome","")},
			],
		}

	async def handle_world_form_submit(self, fields):
		wtexts=get_worlds_texts_for_language(self.language)
		ctx=self.form_context
		if not ctx or ctx.get("type")!="world":
			return
		world_id=ctx.get("id")
		nome=(fields.get("nome") or "").strip()
		if not nome:
			self.form_context=ctx
			await self.send_json({"type":"hub.form","message":wtexts["world_name_invalid"],**self.build_world_form(wtexts,{**fields,"id":world_id})})
			return
		usa_linhagem=fields.get("usa_linhagem_divina")=="sim"
		max_deuses=1
		if usa_linhagem:
			try:
				max_deuses=int(fields.get("max_deuses_linhagem") or 0)
				if max_deuses<1:
					raise ValueError
			except (ValueError, TypeError):
				self.form_context=ctx
				await self.send_json({"type":"hub.form","message":wtexts["world_max_deuses_invalid"],**self.build_world_form(wtexts,{**fields,"id":world_id,"usa_linhagem_divina":usa_linhagem})})
				return
		data={
			"nome":nome,
			"desc":(fields.get("desc") or "").strip(),
			"historia":(fields.get("historia") or "").strip(),
			"usa_linhagem_divina":usa_linhagem,
			"max_deuses_linhagem":max_deuses,
			"moeda_nome":(fields.get("moeda_nome") or "").strip(),
		}
		self.form_context=None
		if world_id:
			world=await self.db_update_world(world_id, data)
			await self.send_json({"type":"hub.history","message":wtexts["world_updated"].format(nome=world.nome)})
			await self.send_world_view(world.id)
		else:
			world=await self.db_create_world(data)
			await self.send_json({"type":"hub.history","message":wtexts["world_created"].format(nome=world.nome)})
			await self.send_world_list()

	@database_sync_to_async
	def db_list_worlds(self):
		from .models import World
		return list(World.objects.filter(owner=self.user))

	@database_sync_to_async
	def db_get_world(self, world_id):
		from .models import World
		try:
			return World.objects.get(id=world_id, owner=self.user)
		except (World.DoesNotExist, ValueError, TypeError):
			return None

	@database_sync_to_async
	def db_create_world(self, data):
		from .models import World
		return World.objects.create(
			owner=self.user,
			nome=data["nome"],
			desc=data.get("desc",""),
			historia=data.get("historia",""),
			usa_linhagem_divina=data.get("usa_linhagem_divina",True),
			max_deuses_linhagem=data.get("max_deuses_linhagem",1),
			moeda_nome=data.get("moeda_nome",""),
		)

	@database_sync_to_async
	def db_update_world(self, world_id, data):
		from .models import World
		world=World.objects.get(id=world_id, owner=self.user)
		world.nome=data["nome"]
		world.desc=data.get("desc","")
		world.historia=data.get("historia","")
		world.usa_linhagem_divina=data.get("usa_linhagem_divina",True)
		world.max_deuses_linhagem=data.get("max_deuses_linhagem",1)
		world.moeda_nome=data.get("moeda_nome","")
		world.save()
		return world

	@database_sync_to_async
	def db_delete_world(self, world_id):
		from .models import World
		try:
			world=World.objects.get(id=world_id, owner=self.user)
		except (World.DoesNotExist, ValueError, TypeError):
			return None
		nome=world.nome
		world.delete()
		return nome

	@database_sync_to_async
	def db_list_published_worlds(self):
		from .models import World
		return list(World.objects.filter(publish_status__in=["public","restricted"]).exclude(owner=self.user).select_related("owner"))

	@database_sync_to_async
	def db_get_published_world(self, world_id):
		from .models import World
		try:
			return World.objects.select_related("owner").get(id=world_id, publish_status__in=["public","restricted"])
		except (World.DoesNotExist, ValueError, TypeError):
			return None

	@database_sync_to_async
	def db_fork_world(self, world_id):
		from .models import World
		try:
			original=World.objects.get(id=world_id, publish_status="public")
		except (World.DoesNotExist, ValueError, TypeError):
			return None
		return World.objects.create(
			owner=self.user, nome=original.nome, desc=original.desc, historia=original.historia,
			usa_linhagem_divina=original.usa_linhagem_divina, max_deuses_linhagem=original.max_deuses_linhagem,
			moeda_nome=original.moeda_nome, source=original,
		)

	@database_sync_to_async
	def db_set_world_publish(self, world_id, status):
		from .models import World
		try:
			world=World.objects.get(id=world_id, owner=self.user)
		except (World.DoesNotExist, ValueError, TypeError):
			return None
		world.publish_status=status
		world.save()
		return world

	@database_sync_to_async
	def db_list_deities(self, world_id):
		from .models import Deity
		return list(Deity.objects.filter(world_id=world_id, world__owner=self.user))

	@database_sync_to_async
	def db_get_deity_view(self, deity_id):
		from .models import Deity
		try:
			deity=Deity.objects.select_related("world").prefetch_related("pais").get(id=deity_id, world__owner=self.user)
		except (Deity.DoesNotExist, ValueError, TypeError):
			return None
		return {
			"id":deity.id,"world_id":deity.world_id,"nome":deity.nome,"dominio":deity.dominio,"sexo":deity.sexo,
			"desc_fisica":deity.desc_fisica,"medo":deity.medo,"vantagens":deity.vantagens,
			"pais_nomes":[p.nome for p in deity.pais.all()],
		}

	@database_sync_to_async
	def db_get_deity_for_edit(self, deity_id):
		from .models import Deity
		try:
			deity=Deity.objects.prefetch_related("pais").get(id=deity_id, world__owner=self.user)
		except (Deity.DoesNotExist, ValueError, TypeError):
			return None
		return {
			"id":deity.id,"world_id":deity.world_id,"nome":deity.nome,"dominio":deity.dominio,"sexo":deity.sexo,
			"desc_fisica":deity.desc_fisica,"medo":deity.medo,"vantagens":deity.vantagens,
			"pais_ids":[p.id for p in deity.pais.all()],
		}

	@database_sync_to_async
	def db_get_deity_basic(self, deity_id):
		from .models import Deity
		try:
			d=Deity.objects.get(id=deity_id, world__owner=self.user)
		except (Deity.DoesNotExist, ValueError, TypeError):
			return None
		return {"id":d.id,"nome":d.nome}

	@database_sync_to_async
	def db_delete_deity(self, deity_id):
		from .models import Deity
		try:
			d=Deity.objects.get(id=deity_id, world__owner=self.user)
		except (Deity.DoesNotExist, ValueError, TypeError):
			return None
		nome=d.nome
		world_id=d.world_id
		d.delete()
		return nome,world_id

	@database_sync_to_async
	def db_get_deity_names(self, deity_ids):
		from .models import Deity
		qs=Deity.objects.filter(id__in=deity_ids, world__owner=self.user)
		by_id={d.id:d.nome for d in qs}
		return [(pid,by_id[pid]) for pid in deity_ids if pid in by_id]

	@database_sync_to_async
	def db_list_deity_candidates(self, world_id, exclude_id, already_selected):
		from .models import Deity
		qs=Deity.objects.filter(world_id=world_id, world__owner=self.user).exclude(id__in=already_selected)
		if exclude_id:
			qs=qs.exclude(id=exclude_id)
		return list(qs)

	@database_sync_to_async
	def db_create_deity(self, data):
		from .models import Deity, World
		world=World.objects.get(id=data["world_id"], owner=self.user)
		deity=Deity.objects.create(
			world=world, nome=data["nome"], dominio=data["dominio"], sexo=data.get("sexo",""),
			desc_fisica=data.get("desc_fisica",""), medo=data.get("medo",""), vantagens=data.get("vantagens",""),
		)
		if data.get("pais_ids"):
			deity.pais.set(Deity.objects.filter(id__in=data["pais_ids"], world=world))
		return deity

	@database_sync_to_async
	def db_update_deity(self, deity_id, data):
		from .models import Deity
		deity=Deity.objects.get(id=deity_id, world__owner=self.user)
		deity.nome=data["nome"]
		deity.dominio=data["dominio"]
		deity.sexo=data.get("sexo","")
		deity.desc_fisica=data.get("desc_fisica","")
		deity.medo=data.get("medo","")
		deity.vantagens=data.get("vantagens","")
		deity.save()
		deity.pais.set(Deity.objects.filter(id__in=data.get("pais_ids",[]), world_id=deity.world_id).exclude(id=deity.id))
		return deity

	@database_sync_to_async
	def db_get_deity_names_for_world(self, world_id, deity_ids):
		from .models import Deity
		qs=Deity.objects.filter(id__in=deity_ids, world_id=world_id, world__owner=self.user)
		by_id={d.id:d.nome for d in qs}
		return [(did,by_id[did]) for did in deity_ids if did in by_id]

	@database_sync_to_async
	def db_list_materias(self, world_id):
		from .models import Materia
		return list(Materia.objects.filter(world_id=world_id, world__owner=self.user))

	@database_sync_to_async
	def db_get_materia_view(self, materia_id):
		from .models import Materia
		try:
			materia=Materia.objects.select_related("world").prefetch_related("deuses","modulos").get(id=materia_id, world__owner=self.user)
		except (Materia.DoesNotExist, ValueError, TypeError):
			return None
		return {
			"id":materia.id,"world_id":materia.world_id,"nome":materia.nome,"desc":materia.desc,
			"deuses_nomes":[d.nome for d in materia.deuses.all()],
			"modulos":[{"id":m.id,"numero":m.numero} for m in materia.modulos.all()],
		}

	@database_sync_to_async
	def db_get_materia_for_edit(self, materia_id):
		from .models import Materia
		try:
			materia=Materia.objects.prefetch_related("deuses").get(id=materia_id, world__owner=self.user)
		except (Materia.DoesNotExist, ValueError, TypeError):
			return None
		return {"id":materia.id,"world_id":materia.world_id,"nome":materia.nome,"desc":materia.desc,"deuses_ids":[d.id for d in materia.deuses.all()]}

	@database_sync_to_async
	def db_get_materia_basic(self, materia_id):
		from .models import Materia
		try:
			m=Materia.objects.get(id=materia_id, world__owner=self.user)
		except (Materia.DoesNotExist, ValueError, TypeError):
			return None
		return {"id":m.id,"nome":m.nome}

	@database_sync_to_async
	def db_delete_materia(self, materia_id):
		from .models import Materia
		try:
			m=Materia.objects.get(id=materia_id, world__owner=self.user)
		except (Materia.DoesNotExist, ValueError, TypeError):
			return None
		nome=m.nome
		world_id=m.world_id
		m.delete()
		return nome,world_id

	@database_sync_to_async
	def db_create_materia(self, data):
		from .models import Materia, World, Deity
		world=World.objects.get(id=data["world_id"], owner=self.user)
		materia=Materia.objects.create(world=world, nome=data["nome"], desc=data["desc"])
		materia.deuses.set(Deity.objects.filter(id__in=data["deuses_ids"], world=world))
		return materia

	@database_sync_to_async
	def db_update_materia(self, materia_id, data):
		from .models import Materia, Deity
		materia=Materia.objects.get(id=materia_id, world__owner=self.user)
		materia.nome=data["nome"]
		materia.desc=data["desc"]
		materia.save()
		materia.deuses.set(Deity.objects.filter(id__in=data["deuses_ids"], world_id=materia.world_id))
		return materia

	@database_sync_to_async
	def db_get_modulo_view(self, modulo_id):
		from .models import Modulo
		try:
			modulo=Modulo.objects.select_related("materia").prefetch_related("habilidades").get(id=modulo_id, materia__world__owner=self.user)
		except (Modulo.DoesNotExist, ValueError, TypeError):
			return None
		return {
			"id":modulo.id,"materia_id":modulo.materia_id,"numero":modulo.numero,"desc":modulo.desc,
			"habilidades":[{"id":h.id,"nome":h.nome} for h in modulo.habilidades.all()],
		}

	@database_sync_to_async
	def db_get_modulo_for_edit(self, modulo_id):
		from .models import Modulo
		try:
			modulo=Modulo.objects.get(id=modulo_id, materia__world__owner=self.user)
		except (Modulo.DoesNotExist, ValueError, TypeError):
			return None
		return {"id":modulo.id,"materia_id":modulo.materia_id,"desc":modulo.desc}

	@database_sync_to_async
	def db_get_modulo_basic(self, modulo_id):
		from .models import Modulo
		try:
			m=Modulo.objects.get(id=modulo_id, materia__world__owner=self.user)
		except (Modulo.DoesNotExist, ValueError, TypeError):
			return None
		return {"id":m.id,"numero":m.numero}

	@database_sync_to_async
	def db_delete_modulo(self, modulo_id):
		from .models import Modulo
		try:
			m=Modulo.objects.get(id=modulo_id, materia__world__owner=self.user)
		except (Modulo.DoesNotExist, ValueError, TypeError):
			return None
		numero=m.numero
		materia_id=m.materia_id
		m.delete()
		return numero,materia_id

	@database_sync_to_async
	def db_create_modulo(self, data):
		from .models import Materia, Modulo
		materia=Materia.objects.get(id=data["materia_id"], world__owner=self.user)
		materia.modulo_counter+=1
		materia.save(update_fields=["modulo_counter"])
		return Modulo.objects.create(materia=materia, numero=materia.modulo_counter, desc=data.get("desc",""))

	@database_sync_to_async
	def db_update_modulo(self, modulo_id, data):
		from .models import Modulo
		modulo=Modulo.objects.get(id=modulo_id, materia__world__owner=self.user)
		modulo.desc=data.get("desc","")
		modulo.save()
		return modulo

	@database_sync_to_async
	def db_habilidade_count(self, modulo_id):
		from .models import Habilidade
		return Habilidade.objects.filter(modulo_id=modulo_id, modulo__materia__world__owner=self.user).count()

	@database_sync_to_async
	def db_get_habilidade_view(self, habilidade_id):
		from .models import Habilidade
		try:
			h=Habilidade.objects.get(id=habilidade_id, modulo__materia__world__owner=self.user)
		except (Habilidade.DoesNotExist, ValueError, TypeError):
			return None
		return {"id":h.id,"modulo_id":h.modulo_id,"nome":h.nome,"descricao":h.descricao,"tipo":h.tipo,"vantagem":h.vantagem}

	@database_sync_to_async
	def db_get_habilidade_for_edit(self, habilidade_id):
		from .models import Habilidade
		try:
			h=Habilidade.objects.get(id=habilidade_id, modulo__materia__world__owner=self.user)
		except (Habilidade.DoesNotExist, ValueError, TypeError):
			return None
		return {"id":h.id,"modulo_id":h.modulo_id,"nome":h.nome,"descricao":h.descricao,"tipo":h.tipo,"vantagem":h.vantagem}

	@database_sync_to_async
	def db_get_habilidade_basic(self, habilidade_id):
		from .models import Habilidade
		try:
			h=Habilidade.objects.get(id=habilidade_id, modulo__materia__world__owner=self.user)
		except (Habilidade.DoesNotExist, ValueError, TypeError):
			return None
		return {"id":h.id,"nome":h.nome}

	@database_sync_to_async
	def db_delete_habilidade(self, habilidade_id):
		from .models import Habilidade
		try:
			h=Habilidade.objects.get(id=habilidade_id, modulo__materia__world__owner=self.user)
		except (Habilidade.DoesNotExist, ValueError, TypeError):
			return None
		nome=h.nome
		modulo_id=h.modulo_id
		h.delete()
		return nome,modulo_id

	@database_sync_to_async
	def db_create_habilidade(self, data):
		from .models import Modulo, Habilidade
		modulo=Modulo.objects.get(id=data["modulo_id"], materia__world__owner=self.user)
		if Habilidade.objects.filter(modulo=modulo).count()>=3:
			return None
		order=Habilidade.objects.filter(modulo=modulo).count()
		return Habilidade.objects.create(modulo=modulo, nome=data["nome"], descricao=data.get("descricao",""), tipo=data.get("tipo","habilidade"), vantagem=data.get("vantagem",""), order=order)

	@database_sync_to_async
	def db_update_habilidade(self, habilidade_id, data):
		from .models import Habilidade
		h=Habilidade.objects.get(id=habilidade_id, modulo__materia__world__owner=self.user)
		h.nome=data["nome"]
		h.descricao=data.get("descricao","")
		h.tipo=data.get("tipo","habilidade")
		h.vantagem=data.get("vantagem","")
		h.save()
		return h

	@database_sync_to_async
	def db_list_items(self, world_id):
		from .models import Item
		return list(Item.objects.filter(world_id=world_id, world__owner=self.user))

	@database_sync_to_async
	def db_get_item_view(self, item_id):
		from .models import Item
		try:
			item=Item.objects.select_related("world","deus").get(id=item_id, world__owner=self.user)
		except (Item.DoesNotExist, ValueError, TypeError):
			return None
		return {"id":item.id,"world_id":item.world_id,"nome":item.nome,"deus_nome":item.deus.nome,"desc_fisica":item.desc_fisica,"efeitos":item.efeitos}

	@database_sync_to_async
	def db_get_item_for_edit(self, item_id):
		from .models import Item
		try:
			item=Item.objects.get(id=item_id, world__owner=self.user)
		except (Item.DoesNotExist, ValueError, TypeError):
			return None
		return {"id":item.id,"world_id":item.world_id,"nome":item.nome,"deus_id":item.deus_id,"desc_fisica":item.desc_fisica,"efeitos":item.efeitos}

	@database_sync_to_async
	def db_get_item_basic(self, item_id):
		from .models import Item
		try:
			i=Item.objects.get(id=item_id, world__owner=self.user)
		except (Item.DoesNotExist, ValueError, TypeError):
			return None
		return {"id":i.id,"nome":i.nome}

	@database_sync_to_async
	def db_delete_item(self, item_id):
		from .models import Item
		try:
			i=Item.objects.get(id=item_id, world__owner=self.user)
		except (Item.DoesNotExist, ValueError, TypeError):
			return None
		nome=i.nome
		world_id=i.world_id
		i.delete()
		return nome,world_id

	@database_sync_to_async
	def db_create_item(self, data):
		from .models import Item, World, Deity
		world=World.objects.get(id=data["world_id"], owner=self.user)
		deus=Deity.objects.get(id=data["deus_id"], world=world)
		return Item.objects.create(world=world, deus=deus, nome=data["nome"], desc_fisica=data.get("desc_fisica",""), efeitos=data.get("efeitos",""))

	@database_sync_to_async
	def db_update_item(self, item_id, data):
		from .models import Item, Deity
		item=Item.objects.get(id=item_id, world__owner=self.user)
		item.nome=data["nome"]
		if data.get("deus_id"):
			item.deus=Deity.objects.get(id=data["deus_id"], world_id=item.world_id)
		item.desc_fisica=data.get("desc_fisica","")
		item.efeitos=data.get("efeitos","")
		item.save()
		return item

	@database_sync_to_async
	def db_create_table(self):
		from .models import Table
		table=Table.objects.create(owner=self.user)
		table.members.add(self.user)
		return table

	@database_sync_to_async
	def db_list_tables(self):
		from django.db.models import Q
		from .models import Table, TableInvite
		public=list(Table.objects.filter(is_private=False).exclude(members=self.user).select_related("owner"))
		invited_ids=TableInvite.objects.filter(invited_user=self.user).values_list("table_id", flat=True)
		invited=list(Table.objects.filter(is_private=True).filter(Q(id__in=invited_ids)|Q(owner=self.user)).exclude(members=self.user).select_related("owner"))
		return public, invited

	@database_sync_to_async
	def db_join_table(self, table_token):
		from .models import Table, TableInvite
		try:
			table=Table.objects.select_related("owner").get(token=table_token)
		except (Table.DoesNotExist, ValueError, ValidationError):
			return None, "not_found"
		if table.is_private and table.owner_id!=self.user.id:
			invite=TableInvite.objects.filter(table=table, invited_user=self.user).first()
			if not invite:
				return None, "private"
			invite.delete()
		table.members.add(self.user)
		return table, None

	@database_sync_to_async
	def db_get_pending_requests_count(self):
		from .models import FriendRequest
		return FriendRequest.objects.filter(receiver=self.user).count()

	@database_sync_to_async
	def db_get_friends(self):
		from .models import Friendship
		return [(f.friend.id,f.friend.username) for f in Friendship.objects.filter(user=self.user).select_related("friend")]

	@database_sync_to_async
	def db_get_friend_and_pending_ids(self):
		from .models import Friendship, FriendRequest
		friend_ids=set(Friendship.objects.filter(user=self.user).values_list("friend_id",flat=True))
		pending_ids=set(FriendRequest.objects.filter(sender=self.user).values_list("receiver_id",flat=True))
		return friend_ids,pending_ids

	@database_sync_to_async
	def db_send_friend_request(self, user_id):
		from .models import Friendship, FriendRequest
		User=get_user_model()
		try:
			target=User.objects.get(id=user_id)
		except User.DoesNotExist:
			return None, "not_found"
		if Friendship.objects.filter(user=self.user, friend=target).exists():
			return target, "already_friends"
		_, created=FriendRequest.objects.get_or_create(sender=self.user, receiver=target)
		if not created:
			return target, "already_sent"
		return target, None

	@database_sync_to_async
	def db_get_friends_for_remove(self):
		from .models import Friendship
		return list(Friendship.objects.filter(user=self.user).select_related("friend"))

	@database_sync_to_async
	def db_remove_friend(self, user_id):
		from .models import Friendship
		User=get_user_model()
		try:
			target=User.objects.get(id=user_id)
		except User.DoesNotExist:
			return None, "not_found"
		Friendship.objects.filter(user=self.user, friend=target).delete()
		Friendship.objects.filter(user=target, friend=self.user).delete()
		return target, None

	@database_sync_to_async
	def db_get_pending_requests(self):
		from .models import FriendRequest
		return list(FriendRequest.objects.filter(receiver=self.user).select_related("sender"))

	@database_sync_to_async
	def db_accept_request(self, request_id):
		from .models import FriendRequest, Friendship
		try:
			req=FriendRequest.objects.select_related("sender").get(id=request_id, receiver=self.user)
		except FriendRequest.DoesNotExist:
			return None, "not_found"
		sender=req.sender
		req.delete()
		Friendship.objects.get_or_create(user=self.user, friend=sender)
		Friendship.objects.get_or_create(user=sender, friend=self.user)
		return sender, None

	@database_sync_to_async
	def db_decline_request(self, request_id):
		from .models import FriendRequest
		try:
			req=FriendRequest.objects.select_related("sender").get(id=request_id, receiver=self.user)
		except FriendRequest.DoesNotExist:
			return None, "not_found"
		sender=req.sender
		req.delete()
		return sender, None


class TableConsumer(BaseJsonConsumer):
	async def connect(self):
		self.user=self.scope["user"]
		if self.user.is_anonymous:
			await self.close()
			return
		self.table_token=self.scope["url_route"]["kwargs"]["table_token"]
		try:
			uuid.UUID(self.table_token)
		except ValueError:
			await self.close()
			return
		table=await self.db_get_table()
		if table is None:
			await self.close()
			return
		self.owner_username=table.owner.username
		self.owner_id=table.owner.id
		self.is_private=table.is_private
		self.active_world_id=table.active_world_id
		self.active_world_nome=table.active_world.nome if table.active_world_id else None
		self.language=await get_consumer_language(self.user)
		self.table_group=f"table_{self.table_token}"
		await presence.claim_connection(self.user.id, self.channel_name)
		texts=get_table_texts_for_language(self.language)
		was_seen=await game.has_been_seen(self.table_token, self.user.id)
		if was_seen:
			join_message=texts["player_reconnected"].format(username=self.user.username)
		else:
			join_message=texts["player_joined"].format(username=self.user.username)
			await game.mark_seen(self.table_token, self.user.id)
		await self.channel_layer.group_send(self.table_group, {
			"type": "forward_json",
			"data": {
				"type": "hub.history",
				"message": join_message,
				"sound": SOUND_TABLE_JOINED,
			},
		})
		await self.channel_layer.group_add(self.table_group, self.channel_name)
		await self.join_personal_group()
		await self.join_global_presence("table", table_owner=self.owner_username)
		await self.set_session_table_token(self.table_token)
		await self.accept()
		self.wizard=None
		self.form_context=None
		await game.player_joined(self.table_token,self.user.id,self.user.username,self.channel_name)
		payload=get_table_payload_for_language(
			self.language, self.table_token, self.owner_username, self.is_private, reverse("rpg_home")
		)
		payload["actions"]=await self.build_actions_list()
		await self.send_json(payload)

	async def disconnect(self, close_code):
		not_anon=hasattr(self, "user") and not self.user.is_anonymous
		if hasattr(self, "table_group"):
			await self.channel_layer.group_discard(self.table_group, self.channel_name)
			if not_anon:
				removed=await game.player_left(self.table_token, self.user.id, self.channel_name)
				if removed:
					texts=get_table_texts_for_language(self.language)
					if await game.is_in_progress(self.table_token) and await game.get_master_id(self.table_token)==self.user.id:
						await game.stop_game(self.table_token)
						await self.channel_layer.group_send(self.table_group,{
							"type":"forward_json",
							"data":{"type":"hub.history","message":texts["game_master_disconnected"]},
						})
						await self.channel_layer.group_send(self.table_group,{"type":"refresh_actions"})
					intentional=getattr(self, "intentional_leave", False)
					if intentional:
						if await game.get_player_count(self.table_token)==0:
							await delete_table_by_token(self.table_token)
						else:
							await self.db_remove_membership()
					if intentional:
						await game.clear_seen(self.table_token, self.user.id)
						leave_message=texts["player_left"].format(username=self.user.username)
					else:
						leave_message=texts["player_connection_lost"].format(username=self.user.username)
					await self.channel_layer.group_send(self.table_group, {
						"type": "forward_json",
						"data": {
							"type": "player.left",
							"username": self.user.username,
							"message": leave_message,
							"sound": SOUND_TABLE_LEAVED,
						},
					})
					if intentional:
						await self.clear_session_table_token()
		if hasattr(self, "personal_group"):
			await self.leave_personal_group()
		if not_anon and await presence.is_current_connection(self.user.id, self.channel_name):
			await presence.release_connection(self.user.id, self.channel_name)
			await self.leave_global_presence()

	async def receive(self, text_data=None, bytes_data=None):
		if text_data is None:
			return
		data=await self.receive_json(text_data)
		if data is None:
			return
		event=data.get("type")
		texts=get_table_texts_for_language(self.language)

		if event=="table.leave":
			if await game.is_in_progress(self.table_token):
				await self.send_json({
					"type":"hub.menu",
					"message":texts["game_leave_confirm_prompt"],
					"actions":[
						{"type":"table.leave.confirm","label":texts["game_leave_confirm_yes"]},
						{"type":"game.wizard.cancel","label":texts["game_leave_cancel"]},
					],
				})
			else:
				self.intentional_leave=True
				await self.send_json({"type":"table.left"})
			return

		if event=="table.leave.confirm":
			self.intentional_leave=True
			await self.send_json({"type":"table.left"})
			return

		if event=="game.wizard.cancel":
			self.wizard=None
			await self.send_current_actions()
			return

		if event=="game.start":
			if await game.is_in_progress(self.table_token):
				await self.send_json({"type":"hub.history","message":texts["game_already_in_progress"]})
				return
			if await game.get_player_count(self.table_token)<2:
				await self.send_json({"type":"hub.history","message":texts["game_start_need_players"]})
				return
			self.wizard={"type":"start","step":"master","data":{}}
			players=await game.get_players(self.table_token)
			actions=[{"type":"game.wizard.select","user_id":uid,"username":uname,"label":uname} for uid,uname in players.items()]
			actions.append({"type":"game.wizard.cancel","label":texts["game_cancel"]})
			await self.send_json({"type":"hub.menu","message":texts["game_select_master"],"actions":actions})
			return

		if event=="game.stop":
			if await game.get_master_id(self.table_token)!=self.user.id:
				return
			await game.stop_game(self.table_token)
			await self.channel_layer.group_send(self.table_group,{
				"type":"forward_json",
				"data":{"type":"hub.history","message":texts["game_stopped"]},
			})
			await self.broadcast_refresh_actions()
			return

		if event=="game.dice.assign":
			if await game.get_master_id(self.table_token)!=self.user.id:
				return
			self.wizard={"type":"dice","step":"player","data":{}}
			await self.send_wizard_player_select(texts,texts["game_dice_select_player"])
			return

		if event=="game.coin.assign":
			if await game.get_master_id(self.table_token)!=self.user.id:
				return
			self.wizard={"type":"coin","step":"player","data":{}}
			await self.send_wizard_player_select(texts,texts["game_coin_select_player"])
			return

		if event=="game.master.pass":
			if await game.get_master_id(self.table_token)!=self.user.id:
				return
			self.wizard={"type":"pass","step":"player","data":{}}
			await self.send_wizard_player_select(texts,texts["game_pass_select"],exclude_self=True)
			return

		if event=="sheet.assign_materia":
			if await game.get_master_id(self.table_token)!=self.user.id:
				return
			if not self.active_world_id:
				return
			candidates=await self.db_list_player_fichas_for_assign(self.active_world_id, list((await game.get_players(self.table_token)).keys()))
			if not candidates:
				await self.send_json({"type":"hub.history","message":texts["assign_materia_no_players"]})
				return
			self.wizard={"type":"assign_materia","step":"player","data":{}}
			actions=[{"type":"materia_assign.wizard.select","value":f"player:{c['ficha_id']}","label":c["username"]} for c in candidates]
			actions.append({"type":"game.wizard.cancel","label":texts["game_cancel"]})
			await self.send_json({"type":"hub.menu","message":texts["assign_materia_select_player"],"actions":actions})
			return

		if event=="materia_assign.wizard.select":
			await self.handle_assign_materia_wizard_select(data,texts)
			return

		if event=="game.wizard.select":
			await self.handle_wizard_select(data,texts)
			return

		if event=="game.wizard.input":
			await self.handle_wizard_input(data.get("value",""),texts)
			return

		if event=="game.dice.roll":
			await self.handle_dice_roll(texts)
			return

		if event=="game.coin.flip":
			await self.handle_coin_flip(texts)
			return

		if event=="chat.send":
			message=data.get("message", "").strip()
			if not message:
				return
			if message.startswith("@"):
				await self.handle_private_message(message, texts)
				return
			if message.startswith("/invite "):
				username=parse_command(message, "/invite")
				if username:
					await self.send_invite(username, texts)
				else:
					await self.send_json({"type": "hub.history", "message": texts["invite_format"]})
				return
			await self.channel_layer.group_send(self.table_group, {
				"type": "forward_json",
				"data": {
					"type": "chat.message",
					"message": texts["chat_message"].format(username=self.user.username, message=message),
					"sound": SOUND_CHAT_MESSAGE,
				},
			})
			return

		if event=="table.invite":
			await self.send_json({"type": "hub.input", "prompt": texts["invite_prompt"], "action": "table.invite.confirm"})
			return

		if event=="table.invite.confirm":
			username=data.get("value", "").strip()
			if username:
				await self.send_invite(username, texts)
			else:
				await self.send_json({"type": "hub.history", "message": texts["invite_format"]})
			return

		if event=="table.world.open":
			if self.user.id!=self.owner_id:
				await self.send_json({"type":"hub.history","message":texts["table_world_owner_only"]})
				return
			own_worlds=await self.db_list_owner_worlds()
			published_worlds=await self.db_list_selectable_published_worlds()
			if not own_worlds and not published_worlds:
				await self.send_json({"type":"hub.history","message":texts["table_world_list_empty"]})
				await self.send_current_actions()
				return
			actions=[{"type":"table.world.select","world_id":w.id,"label":w.nome} for w in own_worlds]
			actions+=[{"type":"table.world.select","world_id":w.id,"label":texts["table_world_published_option"].format(nome=w.nome,owner=w.owner.username)} for w in published_worlds]
			actions.append({"type":"game.wizard.cancel","label":texts["game_cancel"]})
			await self.send_json({"type":"hub.menu","message":texts["table_world_select_prompt"],"actions":actions})
			return

		if event=="table.world.select":
			if self.user.id!=self.owner_id:
				return
			world=await self.db_set_table_world(data.get("world_id"))
			if world is None:
				return
			self.active_world_id=world.id
			self.active_world_nome=world.nome
			await self.channel_layer.group_send(self.table_group,{
				"type":"forward_json",
				"data":{"type":"hub.history","message":texts["table_world_set"].format(nome=world.nome)},
			})
			await self.broadcast_refresh_actions()
			return

		if event=="sheet.open":
			stexts=get_sheets_texts_for_language(self.language)
			await self.send_json({"type":"hub.menu","actions":[
				{"type":"sheet.list","label":stexts["sheet_list_label"]},
				{"type":"sheet.create","label":stexts["sheet_create_label"]},
				{"type":"sheet.browse_published","label":stexts["sheet_browse_published_label"]},
				{"type":"game.wizard.cancel","label":stexts["sheet_back_label"]},
			]})
			return

		if event=="sheet.list":
			await self.send_sheet_list()
			return

		if event=="sheet.browse_published":
			stexts=get_sheets_texts_for_language(self.language)
			if not self.active_world_id:
				await self.send_json({"type":"hub.history","message":stexts["sheet_no_world"]})
				return
			fichas=await self.db_list_published_fichas(self.active_world_id)
			if not fichas:
				await self.send_json({"type":"hub.history","message":stexts["sheet_browse_published_empty"]})
			actions=[{"type":"sheet.view","ficha_id":f.id,"label":stexts["sheet_owner_suffix"].format(nome=f.nome,owner=f.owner.username)} for f in fichas]
			actions.append({"type":"game.wizard.cancel","label":stexts["sheet_back_label"]})
			await self.send_json({"type":"hub.menu","actions":actions})
			return

		if event=="sheet.publish.open":
			stexts=get_sheets_texts_for_language(self.language)
			ficha=await self.db_get_own_ficha_basic(data.get("ficha_id"))
			if ficha is None:
				await self.send_json({"type":"hub.history","message":stexts["sheet_not_found"]})
				return
			await self.send_json({"type":"hub.menu","message":stexts["sheet_publish_prompt"],"actions":[
				{"type":"sheet.publish.set","ficha_id":ficha["id"],"status":"private","label":stexts["sheet_publish_private"]},
				{"type":"sheet.publish.set","ficha_id":ficha["id"],"status":"restricted","label":stexts["sheet_publish_restricted"]},
				{"type":"sheet.view","ficha_id":ficha["id"],"label":stexts["sheet_back_label"]},
			]})
			return

		if event=="sheet.publish.set":
			stexts=get_sheets_texts_for_language(self.language)
			status=data.get("status")
			if status not in ("private","restricted"):
				return
			nome=await self.db_set_ficha_publish(data.get("ficha_id"),status)
			if nome is None:
				await self.send_json({"type":"hub.history","message":stexts["sheet_not_found"]})
				return
			await self.send_json({"type":"hub.history","message":stexts["sheet_published_updated"].format(nome=nome,status=stexts[f"sheet_publish_{status}"])})
			await self.send_sheet_view(data.get("ficha_id"))
			return

		if event=="sheet.export.open":
			stexts=get_sheets_texts_for_language(self.language)
			ficha=await self.db_get_own_ficha_basic(data.get("ficha_id"))
			if ficha is None:
				await self.send_json({"type":"hub.history","message":stexts["sheet_not_found"]})
				return
			actions=self.build_export_actions("ficha",ficha["id"],stexts)
			actions.append({"type":"sheet.view","ficha_id":ficha["id"],"label":stexts["sheet_back_label"]})
			await self.send_json({"type":"hub.menu","actions":actions})
			return

		if event=="sheet.create":
			stexts=get_sheets_texts_for_language(self.language)
			if not self.active_world_id:
				await self.send_json({"type":"hub.history","message":stexts["sheet_no_world"]})
				return
			cfg=await self.db_get_world_config(self.active_world_id)
			self.form_context={"type":"sheet","world_id":self.active_world_id,"id":None,"cfg":cfg}
			await self.send_json({"type":"hub.form",**self.build_sheet_form(stexts,{},cfg)})
			return

		if event=="sheet.view":
			await self.send_sheet_view(data.get("ficha_id"))
			return

		if event=="sheet.edit.open":
			stexts=get_sheets_texts_for_language(self.language)
			ficha_data=await self.db_get_own_ficha_for_edit(data.get("ficha_id"))
			if ficha_data is None:
				await self.send_json({"type":"hub.history","message":stexts["sheet_not_found"]})
				return
			cfg=await self.db_get_world_config(ficha_data["world_id"])
			self.form_context={"type":"sheet","world_id":ficha_data["world_id"],"id":ficha_data["id"],"cfg":cfg}
			await self.send_json({"type":"hub.form",**self.build_sheet_form(stexts,ficha_data,cfg)})
			return

		if event=="sheet.form.submit":
			await self.handle_sheet_form_submit(data.get("fields",{}))
			return

		if event=="sheet.delete.confirm":
			stexts=get_sheets_texts_for_language(self.language)
			ficha=await self.db_get_own_ficha_basic(data.get("ficha_id"))
			if ficha is None:
				await self.send_json({"type":"hub.history","message":stexts["sheet_not_found"]})
				return
			await self.send_json({"type":"hub.menu","message":stexts["sheet_delete_confirm_prompt"].format(nome=ficha["nome"]),"actions":[
				{"type":"sheet.delete","ficha_id":ficha["id"],"label":stexts["sheet_delete_confirm_yes"]},
				{"type":"sheet.view","ficha_id":ficha["id"],"label":stexts["sheet_delete_cancel"]},
			]})
			return

		if event=="sheet.delete":
			stexts=get_sheets_texts_for_language(self.language)
			nome=await self.db_delete_own_ficha(data.get("ficha_id"))
			if nome is None:
				await self.send_json({"type":"hub.history","message":stexts["sheet_not_found"]})
			else:
				await self.send_json({"type":"hub.history","message":stexts["sheet_deleted"].format(nome=nome)})
			await self.send_sheet_list()
			return

		if event=="sheet.wizard.select":
			await self.handle_sheet_wizard_select(data)
			return

		if event=="sheet.wizard.input":
			await self.handle_sheet_wizard_input(data.get("value",""))
			return

		if event=="diary.open":
			await self.send_diary_list()
			return

		if event=="diary.create":
			dgtexts=get_diaries_texts_for_language(self.language)
			if not self.active_world_id:
				await self.send_json({"type":"hub.history","message":dgtexts["diary_no_world"]})
				return
			self.form_context={"type":"diary","world_id":self.active_world_id}
			await self.send_json({"type":"hub.form",**self.build_diary_form(dgtexts)})
			return

		if event=="diary.form.submit":
			await self.handle_diary_form_submit(data.get("fields",{}))
			return

		if event=="diary.view":
			await self.send_diary_view(data.get("diario_id"))
			return

		if event=="diary.delete.confirm":
			dgtexts=get_diaries_texts_for_language(self.language)
			diario=await self.db_get_diario_basic(data.get("diario_id"))
			if diario is None:
				await self.send_json({"type":"hub.history","message":dgtexts["diary_not_found"]})
				return
			await self.send_json({"type":"hub.menu","message":dgtexts["diary_delete_confirm_prompt"].format(nome=diario["nome"]),"actions":[
				{"type":"diary.delete","diario_id":diario["id"],"label":dgtexts["diary_delete_confirm_yes"]},
				{"type":"diary.view","diario_id":diario["id"],"label":dgtexts["diary_delete_cancel"]},
			]})
			return

		if event=="diary.delete":
			dgtexts=get_diaries_texts_for_language(self.language)
			nome=await self.db_delete_diario(data.get("diario_id"))
			if nome is None:
				await self.send_json({"type":"hub.history","message":dgtexts["diary_not_found"]})
			else:
				await self.send_json({"type":"hub.history","message":dgtexts["diary_deleted"].format(nome=nome)})
			await self.send_diary_list()
			return

		if event=="diary.clear.confirm":
			dgtexts=get_diaries_texts_for_language(self.language)
			diario=await self.db_get_diario_basic(data.get("diario_id"))
			if diario is None:
				await self.send_json({"type":"hub.history","message":dgtexts["diary_not_found"]})
				return
			await self.send_json({"type":"hub.menu","message":dgtexts["diary_clear_confirm_prompt"].format(nome=diario["nome"]),"actions":[
				{"type":"diary.clear","diario_id":diario["id"],"label":dgtexts["diary_clear_confirm_yes"]},
				{"type":"diary.view","diario_id":diario["id"],"label":dgtexts["diary_clear_confirm_cancel"]},
			]})
			return

		if event=="diary.clear":
			dgtexts=get_diaries_texts_for_language(self.language)
			nome=await self.db_clear_diario(data.get("diario_id"))
			if nome is None:
				await self.send_json({"type":"hub.history","message":dgtexts["diary_not_found"]})
				return
			await self.send_json({"type":"hub.history","message":dgtexts["diary_cleared"].format(nome=nome)})
			await self.send_diary_view(data.get("diario_id"))
			return

		if event=="diary.export.open":
			dgtexts=get_diaries_texts_for_language(self.language)
			diario=await self.db_get_diario_basic(data.get("diario_id"))
			if diario is None:
				await self.send_json({"type":"hub.history","message":dgtexts["diary_not_found"]})
				return
			actions=self.build_export_actions("diario",diario["id"],dgtexts)
			actions.append({"type":"diary.view","diario_id":diario["id"],"label":dgtexts["diary_back_label"]})
			await self.send_json({"type":"hub.menu","actions":actions})
			return

		if event=="diary.entry.add":
			dgtexts=get_diaries_texts_for_language(self.language)
			diario=await self.db_get_diario_basic(data.get("diario_id"))
			if diario is None:
				await self.send_json({"type":"hub.history","message":dgtexts["diary_not_found"]})
				return
			self.wizard={"type":"diary_entry","data":{"diario_id":diario["id"]}}
			await self.send_json({"type":"hub.input","prompt":dgtexts["diary_entry_prompt"],"action":"diary.entry.wizard.input"})
			return

		if event=="diary.entry.wizard.input":
			await self.handle_diary_entry_wizard_input(data.get("value",""))
			return

		if event=="diary.entries_manage":
			await self.send_diary_entries_manage(data.get("diario_id"))
			return

		if event=="diary.entry.delete.confirm":
			dgtexts=get_diaries_texts_for_language(self.language)
			entry=await self.db_get_diary_entry_basic(data.get("entry_id"))
			if entry is None:
				await self.send_json({"type":"hub.history","message":dgtexts["diary_not_found"]})
				return
			await self.send_json({"type":"hub.menu","message":dgtexts["diary_entry_delete_confirm_prompt"],"actions":[
				{"type":"diary.entry.delete","entry_id":entry["id"],"diario_id":entry["diario_id"],"label":dgtexts["diary_entry_delete_confirm_yes"]},
				{"type":"diary.entries_manage","diario_id":entry["diario_id"],"label":dgtexts["diary_entry_delete_cancel"]},
			]})
			return

		if event=="diary.entry.delete":
			dgtexts=get_diaries_texts_for_language(self.language)
			diario_id=await self.db_delete_diary_entry(data.get("entry_id"))
			if diario_id is None:
				await self.send_json({"type":"hub.history","message":dgtexts["diary_not_found"]})
				return
			await self.send_json({"type":"hub.history","message":dgtexts["diary_entry_deleted"]})
			await self.send_diary_entries_manage(diario_id)
			return

		await self.send_error_json("table_unknown_action")

	async def build_actions_list(self):
		texts=get_table_texts_for_language(self.language)
		in_game=await game.is_in_progress(self.table_token)
		master_id=await game.get_master_id(self.table_token) if in_game else None
		challenge=await game.get_challenge(self.table_token,self.user.id)
		actions=[]
		if in_game:
			if self.user.id==master_id:
				actions+=[
					{"type":"game.dice.assign","label":texts["game_assign_dice"]},
					{"type":"game.coin.assign","label":texts["game_assign_coin"]},
					{"type":"sheet.assign_materia","label":texts["game_assign_materia"]},
					{"type":"game.master.pass","label":texts["game_pass_master"]},
					{"type":"game.stop","label":texts["game_stop"]},
				]
		elif self.user.id==self.owner_id:
			actions.append({"type":"game.start","label":texts["game_start"]})
		if challenge:
			if challenge["type"]=="dice":
				actions.append({"type":"game.dice.roll","label":texts["game_dice_roll"]})
			elif challenge["type"]=="coin":
				flipped=len(challenge.get("results",[]))
				total=challenge["count"]
				actions.append({"type":"game.coin.flip","label":texts["game_coin_flip"].format(current=flipped+1,total=total)})
		if self.user.id==self.owner_id:
			world_label=texts["table_world_current_label"].format(nome=self.active_world_nome) if self.active_world_id else texts["table_world_none_label"]
			actions.append({"type":"table.world.open","label":world_label})
		actions.append({"type":"sheet.open","label":texts["table_sheet_menu_label"]})
		dgtexts=get_diaries_texts_for_language(self.language)
		actions.append({"type":"diary.open","label":dgtexts["diary_menu_label"]})
		actions.append({"type":"table.leave","label":texts["table_leave"]})
		if self.is_private:
			actions.append({"type":"table.invite","label":texts["table_invite_button"]})
		return actions

	async def send_current_actions(self,focus=True):
		await self.send_json({"type":"hub.menu","actions":await self.build_actions_list(),"focus":focus})

	async def broadcast_refresh_actions(self):
		await self.channel_layer.group_send(self.table_group,{"type":"refresh_actions"})

	async def refresh_actions(self,event):
		await self.send_current_actions(focus=False)

	async def send_sheet_list(self):
		stexts=get_sheets_texts_for_language(self.language)
		fichas=await self.db_list_own_fichas()
		if not fichas:
			await self.send_json({"type":"hub.history","message":stexts["sheet_list_empty"]})
		actions=[{"type":"sheet.view","ficha_id":f.id,"label":f.nome} for f in fichas]
		actions.append({"type":"sheet.create","label":stexts["sheet_create_label"]})
		actions.append({"type":"game.wizard.cancel","label":stexts["sheet_back_label"]})
		await self.send_json({"type":"hub.menu","actions":actions})

	async def send_sheet_view(self,ficha_id):
		stexts=get_sheets_texts_for_language(self.language)
		is_master=await game.get_master_id(self.table_token)==self.user.id
		table_player_ids=list((await game.get_players(self.table_token)).keys())
		ficha=await self.db_get_viewable_ficha(ficha_id,self.user.id,is_master,table_player_ids)
		if ficha is None:
			await self.send_json({"type":"hub.history","message":stexts["sheet_not_found"]})
			return
		if ficha=="denied":
			await self.send_json({"type":"hub.history","message":stexts["sheet_permission_denied"]})
			return
		is_owner=ficha["owner_id"]==self.user.id
		yes=stexts["sheet_yes"]
		no=stexts["sheet_no"]
		lines=[
			stexts["sheet_view_nome"].format(nome=ficha["nome"]),
			stexts["sheet_view_sexo"].format(valor=stexts[f"sheet_sexo_{ficha['sexo']}"]),
			stexts["sheet_view_descricao"].format(valor=ficha["descricao"]),
			stexts["sheet_view_semideus"].format(valor=yes if ficha["eh_semideus"] else no),
		]
		if ficha["eh_semideus"]:
			lines.append(stexts["sheet_view_sabe_semideus"].format(valor=yes if ficha["sabe_que_eh_semideus"] else no))
		if ficha["usa_linhagem"]:
			if ficha["deuses_nomes"]:
				lines.append(stexts["sheet_view_linhagem"].format(valor=", ".join(ficha["deuses_nomes"])))
			else:
				lines.append(stexts["sheet_view_linhagem_empty"])
		lines.append(stexts["sheet_view_historia"].format(valor=ficha["historia"] or "-"))
		lines.append(stexts["sheet_view_dracmas"].format(moeda=ficha["moeda"],valor=ficha["dracmas"]))
		lines.append(stexts["sheet_view_medo"].format(valor=ficha["medo"] or "-"))
		lines.append(stexts["sheet_view_vicio"].format(valor=ficha["vicio"] or "-"))
		lines.append(stexts["sheet_view_xp"].format(xp=ficha["xp"],nivel=ficha["nivel"]))
		if ficha["efeitos"]:
			lines.append(stexts["sheet_view_efeitos_header"])
			for texto in ficha["efeitos"]:
				lines.append(stexts["sheet_view_efeito_item"].format(texto=texto))
		else:
			lines.append(stexts["sheet_view_efeitos_empty"])
		if ficha["inventario"]:
			lines.append(stexts["sheet_view_inventario_header"])
			for it in ficha["inventario"]:
				lines.append(stexts["sheet_view_inventario_item"].format(nome=it["nome"],categoria=stexts[f"sheet_item_categoria_{it['categoria']}"]))
		else:
			lines.append(stexts["sheet_view_inventario_empty"])
		if ficha["materias"]:
			lines.append(stexts["sheet_view_materias_header"])
			for nome,nums in ficha["materias"].items():
				modulos_txt=", ".join(str(n) for n in nums)
				lines.append(stexts["sheet_view_materia_item"].format(nome=nome,modulos=modulos_txt))
		else:
			lines.append(stexts["sheet_view_materias_empty"])
		pet=ficha["pet"]
		if pet:
			lines.append(stexts["sheet_view_pet"].format(nome=pet["nome"],tipo=pet["tipo"] or "-",genero=pet["genero"] or "-"))
			for texto in pet["efeitos"]:
				lines.append(stexts["sheet_view_pet_efeito_item"].format(texto=texto))
		else:
			lines.append(stexts["sheet_view_pet_empty"])
		for line in lines:
			await self.send_json({"type":"hub.history","message":line})
		if is_owner:
			await self.send_json({"type":"hub.menu","actions":[
				{"type":"sheet.edit.open","ficha_id":ficha["id"],"label":stexts["sheet_edit_label"]},
				{"type":"sheet.publish.open","ficha_id":ficha["id"],"label":stexts["sheet_publish_label"].format(status=stexts[f"sheet_publish_{ficha['publish_status']}"])},
				{"type":"sheet.export.open","ficha_id":ficha["id"],"label":stexts["export_label"]},
				{"type":"sheet.delete.confirm","ficha_id":ficha["id"],"label":stexts["sheet_delete_label"]},
				{"type":"game.wizard.cancel","label":stexts["sheet_back_label"]},
			]})
		else:
			await self.send_json({"type":"hub.menu","actions":[{"type":"game.wizard.cancel","label":stexts["sheet_back_label"]}]})

	async def send_extras_menu(self):
		stexts=get_sheets_texts_for_language(self.language)
		w=self.wizard
		actions=[]
		for i,texto in enumerate(w["data"].get("efeitos",[])):
			actions.append({"type":"sheet.wizard.select","value":f"remove_efeito:{i}","label":stexts["sheet_remove_efeito_label"].format(texto=texto)})
		for i,item in enumerate(w["data"].get("inventario",[])):
			actions.append({"type":"sheet.wizard.select","value":f"remove_item:{i}","label":stexts["sheet_remove_item_label"].format(nome=item["nome"])})
		if w["data"].get("pet"):
			actions.append({"type":"sheet.wizard.select","value":"remove_pet","label":stexts["sheet_remove_pet_label"]})
		actions.append({"type":"sheet.wizard.select","value":"add_efeito","label":stexts["sheet_add_efeito_label"]})
		actions.append({"type":"sheet.wizard.select","value":"add_item","label":stexts["sheet_add_item_label"]})
		if not w["data"].get("pet"):
			actions.append({"type":"sheet.wizard.select","value":"add_pet","label":stexts["sheet_add_pet_label"]})
		actions.append({"type":"sheet.wizard.select","value":"finish","label":stexts["sheet_finish_label"]})
		await self.send_json({"type":"hub.menu","message":stexts["sheet_extras_menu_prompt"],"actions":actions})

	async def send_linhagem_menu(self):
		stexts=get_sheets_texts_for_language(self.language)
		w=self.wizard
		names=await self.db_get_deity_names_in_world(w["data"]["deuses_ids"])
		actions=[{"type":"sheet.wizard.select","value":f"remove_deus:{did}","label":stexts["sheet_linhagem_remove_label"].format(nome=nome)} for did,nome in names]
		if len(w["data"]["deuses_ids"])<w["data"].get("_max_deuses",1):
			actions.append({"type":"sheet.wizard.select","value":"add_deus","label":stexts["sheet_linhagem_add_label"]})
		actions.append({"type":"sheet.wizard.select","value":"continue","label":stexts["sheet_linhagem_continue_label"]})
		await self.send_json({"type":"hub.menu","message":stexts["sheet_linhagem_menu_prompt"],"actions":actions})

	async def send_pet_efeito_menu(self):
		stexts=get_sheets_texts_for_language(self.language)
		await self.send_json({"type":"hub.menu","message":stexts["sheet_pet_efeito_menu_prompt"],"actions":[
			{"type":"sheet.wizard.select","value":"add","label":stexts["sheet_pet_add_efeito_label"]},
			{"type":"sheet.wizard.select","value":"finish","label":stexts["sheet_pet_finish_label"]},
		]})

	def build_sheet_form(self, stexts, data, cfg):
		is_edit=bool(data.get("id"))
		eh_semideus=data.get("eh_semideus", False)
		if isinstance(eh_semideus, str):
			eh_semideus=eh_semideus=="sim"
		cancel_action="sheet.view" if is_edit else "sheet.list"
		cancel_data={"ficha_id": data.get("id")} if is_edit else {}
		return {
			"title": stexts["sheet_edit_label"] if is_edit else stexts["sheet_create_label"],
			"action": "sheet.form.submit",
			"submit_label": stexts["sheet_save_label"],
			"cancel_action": cancel_action,
			"cancel_data": cancel_data,
			"cancel_label": stexts["sheet_back_label"],
			"fields": [
				{"name":"nome","type":"text","label":stexts["sheet_name_prompt"],"required":True,"value":data.get("nome","")},
				{"name":"sexo","type":"select","label":stexts["sheet_sexo_prompt"],"value":data.get("sexo",""),"options":[
					{"value":"masculino","label":stexts["sheet_sexo_masculino"]},
					{"value":"feminino","label":stexts["sheet_sexo_feminino"]},
				]},
				{"name":"descricao","type":"textarea","label":stexts["sheet_descricao_prompt"],"required":True,"value":data.get("descricao","")},
				{"name":"eh_semideus","type":"select","label":stexts["sheet_semideus_prompt"],"value":"sim" if eh_semideus else "nao","options":[
					{"value":"sim","label":stexts["sheet_semideus_yes"]},
					{"value":"nao","label":stexts["sheet_semideus_no"]},
				]},
				{"name":"sabe_que_eh_semideus","type":"select","label":stexts["sheet_sabe_semideus_prompt"],"value":"sim" if data.get("sabe_que_eh_semideus") else "nao","conditional":{"field":"eh_semideus","equals":"sim"},"options":[
					{"value":"sim","label":stexts["sheet_sabe_semideus_yes"]},
					{"value":"nao","label":stexts["sheet_sabe_semideus_no"]},
				]},
				{"name":"historia","type":"textarea","label":stexts["sheet_historia_prompt"],"value":data.get("historia","")},
				{"name":"dracmas","type":"number","label":stexts["sheet_dracmas_prompt"].format(moeda=cfg["moeda"]),"min":0,"value":data.get("dracmas",0)},
				{"name":"medo","type":"text","label":stexts["sheet_medo_prompt"],"value":data.get("medo","")},
				{"name":"vicio","type":"text","label":stexts["sheet_vicio_prompt"],"value":data.get("vicio","")},
				{"name":"xp","type":"number","label":stexts["sheet_xp_prompt"],"min":0,"value":data.get("xp",0)},
			],
		}

	async def handle_sheet_form_submit(self, fields):
		stexts=get_sheets_texts_for_language(self.language)
		ctx=self.form_context
		if not ctx or ctx.get("type")!="sheet":
			return
		world_id=ctx.get("world_id")
		ficha_id=ctx.get("id")
		cfg=ctx.get("cfg") or await self.db_get_world_config(world_id)
		nome=(fields.get("nome") or "").strip()
		descricao=(fields.get("descricao") or "").strip()
		if not nome or not descricao:
			self.form_context=ctx
			message=stexts["sheet_name_invalid"] if not nome else stexts["sheet_descricao_invalid"]
			await self.send_json({"type":"hub.form","message":message,**self.build_sheet_form(stexts,{**fields,"world_id":world_id,"id":ficha_id},cfg)})
			return
		try:
			dracmas=int(fields.get("dracmas") or 0)
			if dracmas<0:
				raise ValueError
		except (ValueError, TypeError):
			self.form_context=ctx
			await self.send_json({"type":"hub.form","message":stexts["sheet_dracmas_invalid"],**self.build_sheet_form(stexts,{**fields,"world_id":world_id,"id":ficha_id},cfg)})
			return
		try:
			xp=int(fields.get("xp") or 0)
			if xp<0:
				raise ValueError
		except (ValueError, TypeError):
			self.form_context=ctx
			await self.send_json({"type":"hub.form","message":stexts["sheet_xp_invalid"],**self.build_sheet_form(stexts,{**fields,"world_id":world_id,"id":ficha_id},cfg)})
			return
		eh_semideus=fields.get("eh_semideus")=="sim"
		sabe_que_eh_semideus=eh_semideus and fields.get("sabe_que_eh_semideus")=="sim"
		existing=None
		if ficha_id:
			existing=await self.db_get_own_ficha_for_edit(ficha_id)
		self.form_context=None
		self.wizard={"type":"sheet","step":"linhagem_menu" if cfg["usa_linhagem_divina"] else "extras_menu","data":{
			"id":ficha_id,"world_id":world_id,
			"nome":nome,"sexo":fields.get("sexo",""),"descricao":descricao,
			"eh_semideus":eh_semideus,"sabe_que_eh_semideus":sabe_que_eh_semideus,
			"historia":(fields.get("historia") or "").strip(),"dracmas":dracmas,
			"medo":(fields.get("medo") or "").strip(),"vicio":(fields.get("vicio") or "").strip(),"xp":xp,
			"efeitos":existing.get("efeitos",[]) if existing else [],
			"inventario":existing.get("inventario",[]) if existing else [],
			"pet":existing.get("pet") if existing else None,
			"deuses_ids":existing.get("deuses_ids",[]) if existing else [],
			"_moeda":cfg["moeda"],"_usa_linhagem":cfg["usa_linhagem_divina"],"_max_deuses":cfg["max_deuses_linhagem"],
		}}
		if cfg["usa_linhagem_divina"]:
			await self.send_linhagem_menu()
		else:
			await self.send_extras_menu()

	async def handle_sheet_wizard_select(self,data):
		if not self.wizard or self.wizard.get("type")!="sheet":
			return
		w=self.wizard
		stexts=get_sheets_texts_for_language(self.language)
		if w["step"]=="linhagem_menu":
			value=data.get("value") or ""
			if value.startswith("remove_deus:"):
				did=int(value.split(":")[1])
				w["data"]["deuses_ids"]=[d for d in w["data"]["deuses_ids"] if d!=did]
				await self.send_linhagem_menu()
				return
			if value=="add_deus":
				candidates=await self.db_list_world_deities_excluding(w["data"]["world_id"],w["data"]["deuses_ids"])
				if not candidates:
					await self.send_json({"type":"hub.history","message":stexts["sheet_linhagem_select_empty"]})
					await self.send_linhagem_menu()
					return
				actions=[{"type":"sheet.wizard.select","value":f"pick_deus:{c.id}","label":c.nome} for c in candidates]
				await self.send_json({"type":"hub.menu","message":stexts["sheet_linhagem_select_prompt"],"actions":actions})
				return
			if value.startswith("pick_deus:"):
				did=int(value.split(":")[1])
				max_deuses=w["data"].get("_max_deuses",1)
				if did not in w["data"]["deuses_ids"] and len(w["data"]["deuses_ids"])<max_deuses:
					w["data"]["deuses_ids"].append(did)
				await self.send_linhagem_menu()
				return
			if value=="continue":
				w["step"]="extras_menu"
				await self.send_extras_menu()
				return
			return
		if w["step"]=="extras_menu":
			value=data.get("value") or ""
			if value.startswith("remove_efeito:"):
				idx=int(value.split(":")[1])
				efeitos=w["data"].get("efeitos",[])
				if 0<=idx<len(efeitos):
					efeitos.pop(idx)
				await self.send_extras_menu()
				return
			if value.startswith("remove_item:"):
				idx=int(value.split(":")[1])
				inventario=w["data"].get("inventario",[])
				if 0<=idx<len(inventario):
					inventario.pop(idx)
				await self.send_extras_menu()
				return
			if value=="remove_pet":
				w["data"]["pet"]=None
				await self.send_extras_menu()
				return
			if value=="add_efeito":
				w["step"]="efeito_input"
				await self.send_json({"type":"hub.input","prompt":stexts["sheet_efeito_prompt"],"action":"sheet.wizard.input"})
				return
			if value=="add_item":
				w["step"]="item_nome_input"
				await self.send_json({"type":"hub.input","prompt":stexts["sheet_item_nome_prompt"],"action":"sheet.wizard.input"})
				return
			if value=="add_pet":
				w["step"]="pet_nome_input"
				await self.send_json({"type":"hub.input","prompt":stexts["sheet_pet_nome_prompt"],"action":"sheet.wizard.input"})
				return
			if value=="finish":
				await self.finish_sheet_wizard()
				return
			return
		if w["step"]=="item_categoria_select":
			value=data.get("value")
			if value not in ("comida","pocao","item_especial","outros"):
				return
			w["data"]["_pending_item"]["categoria"]=value
			w["data"]["inventario"].append(w["data"].pop("_pending_item"))
			w["step"]="extras_menu"
			await self.send_extras_menu()
			return
		if w["step"]=="pet_genero_select":
			value=data.get("value")
			if value not in ("macho","femea"):
				return
			w["data"]["_pending_pet"]["genero"]=stexts["sheet_pet_genero_macho"] if value=="macho" else stexts["sheet_pet_genero_femea"]
			w["step"]="pet_efeito_menu"
			await self.send_pet_efeito_menu()
			return
		if w["step"]=="pet_efeito_menu":
			value=data.get("value")
			if value=="add":
				w["step"]="pet_efeito_input"
				await self.send_json({"type":"hub.input","prompt":stexts["sheet_pet_efeito_prompt"],"action":"sheet.wizard.input"})
				return
			if value=="finish":
				w["data"]["pet"]=w["data"].pop("_pending_pet")
				w["step"]="extras_menu"
				await self.send_extras_menu()
				return
			return

	async def handle_sheet_wizard_input(self,value):
		if not self.wizard or self.wizard.get("type")!="sheet":
			return
		w=self.wizard
		stexts=get_sheets_texts_for_language(self.language)
		value=value.strip()
		if w["step"]=="efeito_input":
			if value:
				w["data"]["efeitos"].append(value)
			w["step"]="extras_menu"
			await self.send_extras_menu()
			return
		if w["step"]=="item_nome_input":
			if not value:
				w["step"]="extras_menu"
				await self.send_extras_menu()
				return
			w["data"]["_pending_item"]={"nome":value}
			w["step"]="item_categoria_select"
			await self.send_json({"type":"hub.menu","message":stexts["sheet_item_categoria_prompt"],"actions":[
				{"type":"sheet.wizard.select","value":"comida","label":stexts["sheet_item_categoria_comida"]},
				{"type":"sheet.wizard.select","value":"pocao","label":stexts["sheet_item_categoria_pocao"]},
				{"type":"sheet.wizard.select","value":"item_especial","label":stexts["sheet_item_categoria_item_especial"]},
				{"type":"sheet.wizard.select","value":"outros","label":stexts["sheet_item_categoria_outros"]},
			]})
			return
		if w["step"]=="pet_nome_input":
			if not value:
				w["step"]="extras_menu"
				await self.send_extras_menu()
				return
			w["data"]["_pending_pet"]={"nome":value,"tipo":"","efeitos":[]}
			w["step"]="pet_tipo_input"
			await self.send_json({"type":"hub.input","prompt":stexts["sheet_pet_tipo_prompt"],"action":"sheet.wizard.input"})
			return
		if w["step"]=="pet_tipo_input":
			w["data"]["_pending_pet"]["tipo"]=value
			w["step"]="pet_genero_select"
			await self.send_json({"type":"hub.menu","message":stexts["sheet_pet_genero_prompt"],"actions":[
				{"type":"sheet.wizard.select","value":"macho","label":stexts["sheet_pet_genero_macho"]},
				{"type":"sheet.wizard.select","value":"femea","label":stexts["sheet_pet_genero_femea"]},
			]})
			return
		if w["step"]=="pet_efeito_input":
			if value:
				w["data"]["_pending_pet"]["efeitos"].append(value)
			w["step"]="pet_efeito_menu"
			await self.send_pet_efeito_menu()
			return

	async def finish_sheet_wizard(self):
		stexts=get_sheets_texts_for_language(self.language)
		data=self.wizard["data"]
		self.wizard=None
		ficha_id=data.get("id")
		if ficha_id:
			nome=await self.db_update_ficha(ficha_id,data)
			await self.send_json({"type":"hub.history","message":stexts["sheet_updated"].format(nome=nome)})
		else:
			nome=await self.db_create_ficha(data)
			await self.send_json({"type":"hub.history","message":stexts["sheet_created"].format(nome=nome)})
		await self.send_sheet_list()

	async def send_diary_list(self):
		dgtexts=get_diaries_texts_for_language(self.language)
		if not self.active_world_id:
			await self.send_json({"type":"hub.history","message":dgtexts["diary_no_world"]})
			await self.send_current_actions()
			return
		diarios=await self.db_list_diarios(self.active_world_id)
		if not diarios:
			await self.send_json({"type":"hub.history","message":dgtexts["diary_list_empty"]})
		actions=[{"type":"diary.view","diario_id":d.id,"label":d.nome} for d in diarios]
		actions.append({"type":"diary.create","label":dgtexts["diary_create_label"]})
		actions.append({"type":"game.wizard.cancel","label":dgtexts["diary_back_label"]})
		await self.send_json({"type":"hub.menu","actions":actions})

	def build_diary_form(self, dgtexts):
		return {
			"title": dgtexts["diary_create_label"],
			"action": "diary.form.submit",
			"submit_label": dgtexts["diary_save_label"],
			"cancel_action": "diary.open",
			"cancel_label": dgtexts["diary_back_label"],
			"fields": [
				{"name":"nome","type":"text","label":dgtexts["diary_name_prompt"],"required":True,"value":""},
			],
		}

	async def handle_diary_form_submit(self, fields):
		dgtexts=get_diaries_texts_for_language(self.language)
		ctx=self.form_context
		if not ctx or ctx.get("type")!="diary":
			return
		world_id=ctx.get("world_id")
		value=(fields.get("nome") or "").strip()
		if not value:
			self.form_context=ctx
			await self.send_json({"type":"hub.form","message":dgtexts["diary_name_invalid"],**self.build_diary_form(dgtexts)})
			return
		self.form_context=None
		diario=await self.db_create_diario(world_id, value)
		await self.send_json({"type":"hub.history","message":dgtexts["diary_created"].format(nome=diario.nome)})
		await self.send_diary_view(diario.id)

	async def send_diary_view(self, diario_id):
		dgtexts=get_diaries_texts_for_language(self.language)
		diario=await self.db_get_diario_view(diario_id)
		if diario is None:
			await self.send_json({"type":"hub.history","message":dgtexts["diary_not_found"]})
			return
		if not diario["entradas"]:
			await self.send_json({"type":"hub.history","message":dgtexts["diary_entries_empty"]})
		else:
			for e in diario["entradas"]:
				await self.send_json({"type":"hub.history","message":dgtexts["diary_entry_line"].format(data=e["data"],texto=e["texto"])})
		await self.send_json({"type":"hub.menu","actions":[
			{"type":"diary.entry.add","diario_id":diario["id"],"label":dgtexts["diary_entry_add_label"]},
			{"type":"diary.entries_manage","diario_id":diario["id"],"label":dgtexts["diary_entries_manage_label"]},
			{"type":"diary.clear.confirm","diario_id":diario["id"],"label":dgtexts["diary_clear_label"]},
			{"type":"diary.export.open","diario_id":diario["id"],"label":dgtexts["export_label"]},
			{"type":"diary.delete.confirm","diario_id":diario["id"],"label":dgtexts["diary_delete_label"]},
			{"type":"diary.open","label":dgtexts["diary_back_label"]},
		]})

	async def handle_diary_entry_wizard_input(self, value):
		if not self.wizard or self.wizard.get("type")!="diary_entry":
			return
		dgtexts=get_diaries_texts_for_language(self.language)
		diario_id=self.wizard["data"]["diario_id"]
		self.wizard=None
		value=value.strip()
		if value:
			await self.db_add_diary_entry(diario_id, value)
			await self.send_json({"type":"hub.history","message":dgtexts["diary_entry_added"]})
		await self.send_diary_view(diario_id)

	async def send_diary_entries_manage(self, diario_id):
		dgtexts=get_diaries_texts_for_language(self.language)
		entries=await self.db_list_diary_entries(diario_id)
		if not entries:
			await self.send_json({"type":"hub.history","message":dgtexts["diary_entries_manage_empty"]})
		actions=[]
		for e in entries:
			preview=e["texto"] if len(e["texto"])<=40 else e["texto"][:40]+"..."
			actions.append({"type":"diary.entry.delete.confirm","entry_id":e["id"],"label":dgtexts["diary_entry_delete_label"].format(texto=preview)})
		actions.append({"type":"diary.view","diario_id":diario_id,"label":dgtexts["diary_back_label"]})
		await self.send_json({"type":"hub.menu","actions":actions})

	async def send_assign_materia_modulos_menu(self,texts):
		w=self.wizard
		modulos=await self.db_list_modulos_for_materia(w["data"]["materia_id"])
		actions=[]
		for m in modulos:
			if m["id"] in w["data"]["modulos_ids"]:
				actions.append({"type":"materia_assign.wizard.select","value":f"remove_modulo:{m['id']}","label":texts["assign_materia_modulo_remove"].format(numero=m["numero"])})
			else:
				actions.append({"type":"materia_assign.wizard.select","value":f"add_modulo:{m['id']}","label":texts["assign_materia_modulo_add"].format(numero=m["numero"])})
		actions.append({"type":"materia_assign.wizard.select","value":"confirm","label":texts["assign_materia_modulo_confirm"]})
		await self.send_json({"type":"hub.menu","message":texts["assign_materia_modulos_prompt"],"actions":actions})

	async def handle_assign_materia_wizard_select(self,data,texts):
		if not self.wizard or self.wizard.get("type")!="assign_materia":
			return
		w=self.wizard
		value=data.get("value") or ""
		if w["step"]=="player" and value.startswith("player:"):
			ficha_id=int(value.split(":")[1])
			w["data"]["ficha_id"]=ficha_id
			materias=await self.db_list_materias_for_world(self.active_world_id)
			if not materias:
				self.wizard=None
				await self.send_json({"type":"hub.history","message":texts["assign_materia_no_materias"]})
				return
			w["step"]="materia"
			actions=[{"type":"materia_assign.wizard.select","value":f"materia:{m.id}","label":m.nome} for m in materias]
			actions.append({"type":"game.wizard.cancel","label":texts["game_cancel"]})
			await self.send_json({"type":"hub.menu","message":texts["assign_materia_select_materia"],"actions":actions})
			return
		if w["step"]=="materia" and value.startswith("materia:"):
			materia_id=int(value.split(":")[1])
			w["data"]["materia_id"]=materia_id
			w["data"]["modulos_ids"]=[]
			w["step"]="mode"
			await self.send_json({"type":"hub.menu","message":texts["assign_materia_mode_prompt"],"actions":[
				{"type":"materia_assign.wizard.select","value":"all","label":texts["assign_materia_mode_all"]},
				{"type":"materia_assign.wizard.select","value":"select","label":texts["assign_materia_mode_select"]},
			]})
			return
		if w["step"]=="mode":
			if value=="all":
				modulos=await self.db_list_modulos_for_materia(w["data"]["materia_id"])
				w["data"]["modulos_ids"]=[m["id"] for m in modulos]
				await self.commit_assign_materia(texts)
				return
			if value=="select":
				w["step"]="modulos_menu"
				await self.send_assign_materia_modulos_menu(texts)
				return
			return
		if w["step"]=="modulos_menu":
			if value.startswith("add_modulo:"):
				mid=int(value.split(":")[1])
				if mid not in w["data"]["modulos_ids"]:
					w["data"]["modulos_ids"].append(mid)
				await self.send_assign_materia_modulos_menu(texts)
				return
			if value.startswith("remove_modulo:"):
				mid=int(value.split(":")[1])
				w["data"]["modulos_ids"]=[m for m in w["data"]["modulos_ids"] if m!=mid]
				await self.send_assign_materia_modulos_menu(texts)
				return
			if value=="confirm":
				await self.commit_assign_materia(texts)
				return
			return

	async def commit_assign_materia(self,texts):
		w=self.wizard
		self.wizard=None
		result=await self.db_assign_modulos_to_ficha(w["data"]["ficha_id"], w["data"]["modulos_ids"])
		if result is None:
			await self.send_current_actions()
			return
		ficha_owner_id,ficha_nome,materia_nome=result
		await self.channel_layer.group_send(f"user_{ficha_owner_id}",{
			"type":"forward_json","data":{"type":"hub.history","message":texts["assign_materia_success"].format(materia=materia_nome,jogador=ficha_nome)},
		})
		if ficha_owner_id!=self.user.id:
			await self.send_json({"type":"hub.history","message":texts["assign_materia_success"].format(materia=materia_nome,jogador=ficha_nome)})
		await self.send_current_actions()

	async def send_wizard_player_select(self,texts,prompt,exclude_self=False):
		players=await game.get_players(self.table_token)
		actions=[]
		for uid,uname in players.items():
			if exclude_self and uid==self.user.id:
				continue
			actions.append({"type":"game.wizard.select","user_id":uid,"username":uname,"label":uname})
		actions.append({"type":"game.wizard.cancel","label":texts["game_cancel"]})
		await self.send_json({"type":"hub.menu","message":prompt,"actions":actions})

	async def handle_wizard_select(self,data,texts):
		if not self.wizard:
			return
		w=self.wizard
		if w["type"]=="start" and w["step"]=="master":
			uid=data.get("user_id")
			uname=data.get("username")
			if uid is None:
				return
			await game.start_game(self.table_token,uid,uname)
			self.wizard=None
			for player_id in await game.get_players(self.table_token):
				msg=texts["game_started_for_master"] if player_id==uid else texts["game_started_for_player"].format(master=uname)
				await self.channel_layer.group_send(f"user_{player_id}",{
					"type":"forward_json","data":{"type":"hub.history","message":msg},
				})
			await self.broadcast_refresh_actions()
			return
		if w["type"]=="dice" and w["step"]=="player":
			uid=data.get("user_id")
			uname=data.get("username")
			if uid is None:
				return
			w["data"]["player_id"]=uid
			w["data"]["player_username"]=uname
			w["step"]="sides"
			await self.send_json({"type":"hub.input","prompt":texts["game_dice_sides_prompt"],"action":"game.wizard.input"})
			return
		if w["type"]=="dice" and w["step"]=="condition":
			op=data.get("value")
			if op not in ("gt","gte","lt","lte","eq"):
				return
			w["data"]["condition"]=op
			w["step"]="target"
			sides=w["data"]["sides"]
			await self.send_json({"type":"hub.input","prompt":texts["game_dice_target_prompt"].format(sides=sides),"action":"game.wizard.input"})
			return
		if w["type"]=="coin" and w["step"]=="player":
			uid=data.get("user_id")
			uname=data.get("username")
			if uid is None:
				return
			w["data"]["player_id"]=uid
			w["data"]["player_username"]=uname
			w["step"]="count"
			await self.send_json({"type":"hub.input","prompt":texts["game_coin_count_prompt"],"action":"game.wizard.input"})
			return
		if w["type"]=="pass" and w["step"]=="player":
			uid=data.get("user_id")
			uname=data.get("username")
			if uid is None:
				return
			old_uname=self.user.username
			await game.set_master(self.table_token,uid,uname)
			self.wizard=None
			for player_id in await game.get_players(self.table_token):
				if player_id==self.user.id:
					msg=texts["game_passed_from_old"].format(new_master=uname)
				elif player_id==uid:
					msg=texts["game_passed_to_new"]
				else:
					msg=texts["game_passed_to_others"].format(old_master=old_uname,new_master=uname)
				await self.channel_layer.group_send(f"user_{player_id}",{
					"type":"forward_json","data":{"type":"hub.history","message":msg},
				})
			await self.broadcast_refresh_actions()
			return

	async def handle_wizard_input(self,value,texts):
		if not self.wizard:
			return
		w=self.wizard
		if w["type"]=="dice" and w["step"]=="sides":
			try:
				sides=int(value)
				if not 2<=sides<=100:
					raise ValueError
			except ValueError:
				await self.send_json({"type":"hub.input","prompt":texts["game_dice_sides_invalid"],"action":"game.wizard.input"})
				return
			w["data"]["sides"]=sides
			w["step"]="condition"
			actions=[
				{"type":"game.wizard.select","value":"gte","label":texts["game_dice_cond_gte"]},
				{"type":"game.wizard.select","value":"lte","label":texts["game_dice_cond_lte"]},
				{"type":"game.wizard.select","value":"gt","label":texts["game_dice_cond_gt"]},
				{"type":"game.wizard.select","value":"lt","label":texts["game_dice_cond_lt"]},
				{"type":"game.wizard.select","value":"eq","label":texts["game_dice_cond_eq"]},
			]
			await self.send_json({"type":"hub.menu","message":texts["game_dice_select_condition"],"actions":actions})
			return
		if w["type"]=="dice" and w["step"]=="target":
			sides=w["data"]["sides"]
			try:
				target=int(value)
				if not 1<=target<=sides:
					raise ValueError
			except ValueError:
				await self.send_json({"type":"hub.input","prompt":texts["game_dice_target_invalid"].format(sides=sides),"action":"game.wizard.input"})
				return
			target_pid=w["data"]["player_id"]
			player_uname=w["data"]["player_username"]
			op=w["data"]["condition"]
			cond_text=texts[f"game_dice_cond_text_{op}"].format(target=target)
			self.wizard=None
			await game.set_challenge(self.table_token,target_pid,{"type":"dice","sides":sides,"condition":op,"target":target})
			for player_id in await game.get_players(self.table_token):
				if player_id==target_pid:
					msg=texts["game_dice_challenge_self"].format(sides=sides,condition=cond_text)
				else:
					msg=texts["game_dice_challenge_others"].format(player=player_uname,sides=sides,condition=cond_text)
				await self.channel_layer.group_send(f"user_{player_id}",{
					"type":"forward_json","data":{"type":"hub.history","message":msg},
				})
			await self.broadcast_refresh_actions()
			return
		if w["type"]=="coin" and w["step"]=="count":
			try:
				count=int(value)
				if not 1<=count<=20:
					raise ValueError
			except ValueError:
				await self.send_json({"type":"hub.input","prompt":texts["game_coin_count_invalid"],"action":"game.wizard.input"})
				return
			w["data"]["count"]=count
			w["step"]="heads"
			await self.send_json({"type":"hub.input","prompt":texts["game_coin_heads_prompt"].format(count=count),"action":"game.wizard.input"})
			return
		if w["type"]=="coin" and w["step"]=="heads":
			count=w["data"]["count"]
			parsed=game.parse_coin_cond(value)
			if parsed is None:
				await self.send_json({"type":"hub.input","prompt":texts["game_coin_cond_invalid"],"action":"game.wizard.input"})
				return
			n,op=parsed
			if n<0 or n>count:
				await self.send_json({"type":"hub.input","prompt":texts["game_coin_cond_exceeds_total"].format(max=count),"action":"game.wizard.input"})
				return
			w["data"]["heads"]=(n,op)
			remaining=count-n
			w["step"]="tails"
			await self.send_json({"type":"hub.input","prompt":texts["game_coin_tails_prompt"].format(remaining=remaining),"action":"game.wizard.input"})
			return
		if w["type"]=="coin" and w["step"]=="tails":
			count=w["data"]["count"]
			heads_n,_=w["data"]["heads"]
			remaining=count-heads_n
			parsed=game.parse_coin_cond(value)
			if parsed is None:
				await self.send_json({"type":"hub.input","prompt":texts["game_coin_cond_invalid"],"action":"game.wizard.input"})
				return
			n,op=parsed
			if n<0 or n>remaining:
				await self.send_json({"type":"hub.input","prompt":texts["game_coin_cond_exceeds_total"].format(max=remaining),"action":"game.wizard.input"})
				return
			tails=(n,op)
			heads=w["data"]["heads"]
			target_pid=w["data"]["player_id"]
			player_uname=w["data"]["player_username"]
			cond_text=self.build_coin_condition_text(texts,count,heads,tails)
			self.wizard=None
			await game.set_challenge(self.table_token,target_pid,{"type":"coin","count":count,"heads":heads,"tails":tails,"results":[]})
			for player_id in await game.get_players(self.table_token):
				if player_id==target_pid:
					msg=texts["game_coin_challenge_self"].format(count=count,condition=cond_text)
				else:
					msg=texts["game_coin_challenge_others"].format(player=player_uname,count=count,condition=cond_text)
				await self.channel_layer.group_send(f"user_{player_id}",{
					"type":"forward_json","data":{"type":"hub.history","message":msg},
				})
			await self.broadcast_refresh_actions()
			return

	async def handle_dice_roll(self,texts):
		challenge=await game.get_challenge(self.table_token,self.user.id)
		if not challenge or challenge["type"]!="dice":
			await self.send_json({"type":"hub.history","message":texts["game_no_challenge"]})
			return
		result=game.roll_die(challenge["sides"])
		for player_id in await game.get_players(self.table_token):
			if player_id==self.user.id:
				msg=texts["game_dice_rolled_self"].format(result=result)
			else:
				msg=texts["game_dice_rolled_others"].format(player=self.user.username,result=result)
			await self.channel_layer.group_send(f"user_{player_id}",{
				"type":"forward_json","data":{"type":"hub.history","message":msg,"sound":SOUND_DICE_ROLL},
			})
		success=game.check_dice(result,challenge["condition"],challenge["target"])
		result_msg=texts["game_dice_success"] if success else texts["game_dice_failure"]
		await self.channel_layer.group_send(self.table_group,{
			"type":"forward_json","data":{"type":"hub.history","message":result_msg},
		})
		await game.clear_challenge(self.table_token,self.user.id)
		await self.broadcast_refresh_actions()

	async def handle_coin_flip(self,texts):
		challenge=await game.get_challenge(self.table_token,self.user.id)
		if not challenge or challenge["type"]!="coin":
			await self.send_json({"type":"hub.history","message":texts["game_no_challenge"]})
			return
		result=game.flip_coin()
		challenge["results"].append(result)
		await game.set_challenge(self.table_token,self.user.id,challenge)
		flipped=len(challenge["results"])
		total=challenge["count"]
		if result=="heads":
			msg_self=texts["game_coin_flipped_self_heads"]
			msg_others=texts["game_coin_flipped_heads"].format(player=self.user.username)
		else:
			msg_self=texts["game_coin_flipped_self_tails"]
			msg_others=texts["game_coin_flipped_tails"].format(player=self.user.username)
		for player_id in await game.get_players(self.table_token):
			msg=msg_self if player_id==self.user.id else msg_others
			await self.channel_layer.group_send(f"user_{player_id}",{
				"type":"forward_json","data":{"type":"hub.history","message":msg,"sound":SOUND_COIN_FLIP},
			})
		if flipped>=total:
			heads_count=challenge["results"].count("heads")
			tails_count=challenge["results"].count("tails")
			heads_n,heads_op=challenge["heads"]
			tails_n,tails_op=challenge["tails"]
			heads_ok=(heads_op=="exact" and heads_n==0) or game.check_coin_count(heads_count,heads_op,heads_n)
			tails_ok=(tails_op=="exact" and tails_n==0) or game.check_coin_count(tails_count,tails_op,tails_n)
			success=heads_ok and tails_ok
			result_msg=texts["game_coin_success"] if success else texts["game_coin_failure"]
			await self.channel_layer.group_send(self.table_group,{
				"type":"forward_json","data":{"type":"hub.history","message":result_msg},
			})
			await game.clear_challenge(self.table_token,self.user.id)
			await self.broadcast_refresh_actions()
		else:
			await self.send_current_actions(focus=False)

	def build_coin_cond_phrase(self,texts,n,op,side_key):
		side=texts[side_key]
		if op=="exact":
			key="game_coin_phrase_exact_singular" if n==1 else "game_coin_phrase_exact_plural"
			return texts[key].format(n=n,side=side)
		return texts[f"game_coin_phrase_{op}"].format(n=n,side=side)

	def build_coin_condition_text(self,texts,count,heads,tails):
		heads_n,heads_op=heads
		tails_n,tails_op=tails
		parts=[]
		if not (heads_n==0 and heads_op=="exact"):
			parts.append(self.build_coin_cond_phrase(texts,heads_n,heads_op,"game_coin_side_heads"))
		if not (tails_n==0 and tails_op=="exact"):
			parts.append(self.build_coin_cond_phrase(texts,tails_n,tails_op,"game_coin_side_tails"))
		if not parts:
			return ""
		if len(parts)==1:
			return parts[0]
		return texts["game_coin_phrase_combined"].format(a=parts[0],b=parts[1])

	async def send_invite(self, username, texts):
		recipient, error=await self.db_invite_user(username)
		if error=="not_found":
			await self.send_json({"type": "hub.history", "message": texts["invite_user_not_found"]})
			return
		await self.channel_layer.group_send(f"user_{recipient.id}", {
			"type": "forward_json",
			"data": {"type": "hub.history", "message": texts["invite_received"].format(owner=self.user.username)},
		})
		await self.send_json({"type": "hub.history", "message": texts["invite_sent"].format(username=username)})

	@database_sync_to_async
	def db_get_table(self):
		from .models import Table
		try:
			return Table.objects.select_related("owner","active_world").get(token=self.table_token, members=self.user)
		except Table.DoesNotExist:
			return None

	@database_sync_to_async
	def db_remove_membership(self):
		from .models import Table
		table=Table.objects.filter(token=self.table_token).first()
		if table:
			table.members.remove(self.user)

	@database_sync_to_async
	def db_list_owner_worlds(self):
		from .models import World
		return list(World.objects.filter(owner=self.user))

	@database_sync_to_async
	def db_list_selectable_published_worlds(self):
		from .models import World
		return list(World.objects.filter(publish_status__in=["public","restricted"]).exclude(owner=self.user).select_related("owner"))

	@database_sync_to_async
	def db_set_table_world(self, world_id):
		from django.db.models import Q
		from .models import Table, World
		try:
			world=World.objects.get(Q(owner=self.user)|Q(publish_status__in=["public","restricted"]), id=world_id)
		except (World.DoesNotExist, ValueError, TypeError):
			return None
		Table.objects.filter(token=self.table_token).update(active_world=world)
		return world

	@database_sync_to_async
	def db_get_world_moeda(self, world_id):
		from .models import World
		try:
			return World.objects.get(id=world_id).moeda_label()
		except (World.DoesNotExist, ValueError, TypeError):
			return "moeda"

	@database_sync_to_async
	def db_get_world_config(self, world_id):
		from .models import World
		try:
			w=World.objects.get(id=world_id)
		except (World.DoesNotExist, ValueError, TypeError):
			return {"moeda":"moeda","usa_linhagem_divina":False,"max_deuses_linhagem":1}
		return {"moeda":w.moeda_label(),"usa_linhagem_divina":w.usa_linhagem_divina,"max_deuses_linhagem":w.max_deuses_linhagem}

	@database_sync_to_async
	def db_list_world_deities_excluding(self, world_id, exclude_ids):
		from .models import Deity
		return list(Deity.objects.filter(world_id=world_id).exclude(id__in=exclude_ids))

	@database_sync_to_async
	def db_get_deity_names_in_world(self, deity_ids):
		from .models import Deity
		qs=Deity.objects.filter(id__in=deity_ids)
		by_id={d.id:d.nome for d in qs}
		return [(did,by_id[did]) for did in deity_ids if did in by_id]

	@database_sync_to_async
	def db_list_player_fichas_for_assign(self, world_id, player_ids):
		from .models import Ficha
		result=[]
		for uid in player_ids:
			ficha=Ficha.objects.filter(world_id=world_id, owner_id=uid).order_by("-created_at").first()
			if ficha:
				result.append({"ficha_id":ficha.id,"username":ficha.owner.username})
		return result

	@database_sync_to_async
	def db_list_materias_for_world(self, world_id):
		from .models import Materia
		return list(Materia.objects.filter(world_id=world_id))

	@database_sync_to_async
	def db_list_modulos_for_materia(self, materia_id):
		from .models import Modulo
		return [{"id":m.id,"numero":m.numero} for m in Modulo.objects.filter(materia_id=materia_id)]

	@database_sync_to_async
	def db_assign_modulos_to_ficha(self, ficha_id, modulo_ids):
		from .models import Ficha, FichaModulo
		try:
			ficha=Ficha.objects.select_related("owner").get(id=ficha_id)
		except Ficha.DoesNotExist:
			return None
		if not modulo_ids:
			return None
		materia_nome=None
		from .models import Modulo
		first_modulo=Modulo.objects.filter(id=modulo_ids[0]).select_related("materia").first()
		if first_modulo:
			materia_nome=first_modulo.materia.nome
		for mid in modulo_ids:
			FichaModulo.objects.get_or_create(ficha=ficha, modulo_id=mid)
		return ficha.owner_id,ficha.nome,materia_nome or ""

	@database_sync_to_async
	def db_list_diarios(self, world_id):
		from .models import Diario
		return list(Diario.objects.filter(world_id=world_id))

	@database_sync_to_async
	def db_create_diario(self, world_id, nome):
		from .models import Diario
		return Diario.objects.create(world_id=world_id, nome=nome)

	@database_sync_to_async
	def db_get_diario_view(self, diario_id):
		from .models import Diario
		try:
			diario=Diario.objects.prefetch_related("entradas").get(id=diario_id)
		except (Diario.DoesNotExist, ValueError, TypeError):
			return None
		return {
			"id":diario.id,"nome":diario.nome,
			"entradas":[{"id":e.id,"texto":e.texto,"data":e.created_at.strftime("%d/%m/%Y %H:%M")} for e in diario.entradas.all()],
		}

	@database_sync_to_async
	def db_get_diario_basic(self, diario_id):
		from .models import Diario
		try:
			d=Diario.objects.get(id=diario_id)
		except (Diario.DoesNotExist, ValueError, TypeError):
			return None
		return {"id":d.id,"nome":d.nome}

	@database_sync_to_async
	def db_delete_diario(self, diario_id):
		from .models import Diario
		try:
			d=Diario.objects.get(id=diario_id)
		except (Diario.DoesNotExist, ValueError, TypeError):
			return None
		nome=d.nome
		d.delete()
		return nome

	@database_sync_to_async
	def db_clear_diario(self, diario_id):
		from .models import Diario
		try:
			d=Diario.objects.get(id=diario_id)
		except (Diario.DoesNotExist, ValueError, TypeError):
			return None
		d.entradas.all().delete()
		return d.nome

	@database_sync_to_async
	def db_add_diary_entry(self, diario_id, texto):
		from .models import DiarioEntrada
		return DiarioEntrada.objects.create(diario_id=diario_id, texto=texto)

	@database_sync_to_async
	def db_list_diary_entries(self, diario_id):
		from .models import DiarioEntrada
		return [{"id":e.id,"texto":e.texto} for e in DiarioEntrada.objects.filter(diario_id=diario_id)]

	@database_sync_to_async
	def db_get_diary_entry_basic(self, entry_id):
		from .models import DiarioEntrada
		try:
			e=DiarioEntrada.objects.get(id=entry_id)
		except (DiarioEntrada.DoesNotExist, ValueError, TypeError):
			return None
		return {"id":e.id,"diario_id":e.diario_id}

	@database_sync_to_async
	def db_delete_diary_entry(self, entry_id):
		from .models import DiarioEntrada
		try:
			e=DiarioEntrada.objects.get(id=entry_id)
		except (DiarioEntrada.DoesNotExist, ValueError, TypeError):
			return None
		diario_id=e.diario_id
		e.delete()
		return diario_id

	@database_sync_to_async
	def db_list_own_fichas(self):
		from .models import Ficha
		return list(Ficha.objects.filter(owner=self.user).only("id","nome"))

	@database_sync_to_async
	def db_get_viewable_ficha(self, ficha_id, requester_id, is_master, table_player_ids):
		from .models import Ficha
		try:
			ficha=Ficha.objects.select_related("world").prefetch_related("efeitos","inventario","pet__efeitos","linhagem__deidade","modulos_atribuidos__modulo__materia").get(id=ficha_id)
		except (Ficha.DoesNotExist, ValueError, TypeError):
			return None
		if ficha.owner_id!=requester_id:
			if ficha.publish_status!="restricted":
				if not (is_master and ficha.owner_id in table_player_ids):
					return "denied"
		pet=getattr(ficha,"pet",None)
		materias={}
		for fm in ficha.modulos_atribuidos.all():
			materias.setdefault(fm.modulo.materia.nome,[]).append(fm.modulo.numero)
		return {
			"id":ficha.id,"owner_id":ficha.owner_id,"nome":ficha.nome,"sexo":ficha.sexo,
			"descricao":ficha.descricao,"eh_semideus":ficha.eh_semideus,"sabe_que_eh_semideus":ficha.sabe_que_eh_semideus,
			"historia":ficha.historia,"dracmas":ficha.dracmas,"medo":ficha.medo,"vicio":ficha.vicio,
			"xp":ficha.xp,"nivel":ficha.level(),"moeda":ficha.world.moeda_label(),"publish_status":ficha.publish_status,
			"usa_linhagem":ficha.world.usa_linhagem_divina,
			"deuses_nomes":[l.deidade.nome for l in ficha.linhagem.all()],
			"materias":{nome:sorted(nums) for nome,nums in materias.items()},
			"efeitos":[e.texto for e in ficha.efeitos.all()],
			"inventario":[{"nome":it.nome,"categoria":it.categoria} for it in ficha.inventario.all()],
			"pet":({"nome":pet.nome,"tipo":pet.tipo,"genero":pet.genero,"efeitos":[e.texto for e in pet.efeitos.all()]} if pet else None),
		}

	@database_sync_to_async
	def db_list_published_fichas(self, world_id):
		from .models import Ficha
		return list(Ficha.objects.filter(world_id=world_id,publish_status="restricted").exclude(owner=self.user).select_related("owner"))

	@database_sync_to_async
	def db_set_ficha_publish(self, ficha_id, status):
		from .models import Ficha
		try:
			ficha=Ficha.objects.get(id=ficha_id, owner=self.user)
		except (Ficha.DoesNotExist, ValueError, TypeError):
			return None
		ficha.publish_status=status
		ficha.save()
		return ficha.nome

	@database_sync_to_async
	def db_get_own_ficha_for_edit(self, ficha_id):
		from .models import Ficha
		try:
			ficha=Ficha.objects.select_related("world").prefetch_related("efeitos","inventario","pet__efeitos","linhagem__deidade","modulos_atribuidos__modulo").get(id=ficha_id, owner=self.user)
		except (Ficha.DoesNotExist, ValueError, TypeError):
			return None
		pet=getattr(ficha,"pet",None)
		return {
			"id":ficha.id,"world_id":ficha.world_id,"nome":ficha.nome,"sexo":ficha.sexo,
			"descricao":ficha.descricao,"eh_semideus":ficha.eh_semideus,"sabe_que_eh_semideus":ficha.sabe_que_eh_semideus,
			"historia":ficha.historia,"dracmas":ficha.dracmas,"medo":ficha.medo,"vicio":ficha.vicio,"xp":ficha.xp,
			"efeitos":[e.texto for e in ficha.efeitos.all()],
			"inventario":[{"nome":it.nome,"categoria":it.categoria} for it in ficha.inventario.all()],
			"pet":({"nome":pet.nome,"tipo":pet.tipo,"genero":pet.genero,"efeitos":[e.texto for e in pet.efeitos.all()]} if pet else None),
			"deuses_ids":[l.deidade_id for l in ficha.linhagem.all()],
			"modulos_ids":[fm.modulo_id for fm in ficha.modulos_atribuidos.all()],
		}

	@database_sync_to_async
	def db_get_own_ficha_basic(self, ficha_id):
		from .models import Ficha
		try:
			f=Ficha.objects.get(id=ficha_id, owner=self.user)
		except (Ficha.DoesNotExist, ValueError, TypeError):
			return None
		return {"id":f.id,"nome":f.nome}

	@database_sync_to_async
	def db_delete_own_ficha(self, ficha_id):
		from .models import Ficha
		try:
			f=Ficha.objects.get(id=ficha_id, owner=self.user)
		except (Ficha.DoesNotExist, ValueError, TypeError):
			return None
		nome=f.nome
		f.delete()
		return nome

	@database_sync_to_async
	def db_create_ficha(self, data):
		from django.db import transaction
		from .models import Ficha, FichaEfeito, FichaItemInventario, FichaPet, FichaPetEfeito, FichaDeidade, FichaModulo, World
		with transaction.atomic():
			world=World.objects.get(id=data["world_id"])
			ficha=Ficha.objects.create(
				owner=self.user, world=world, nome=data["nome"], descricao=data["descricao"], sexo=data["sexo"],
				eh_semideus=data.get("eh_semideus",False), sabe_que_eh_semideus=data.get("sabe_que_eh_semideus",False),
				historia=data.get("historia",""), dracmas=data.get("dracmas",0), medo=data.get("medo",""),
				vicio=data.get("vicio",""), xp=data.get("xp",0),
			)
			for i,texto in enumerate(data.get("efeitos",[])):
				FichaEfeito.objects.create(ficha=ficha, texto=texto, order=i)
			for i,item in enumerate(data.get("inventario",[])):
				FichaItemInventario.objects.create(ficha=ficha, nome=item["nome"], categoria=item["categoria"], order=i)
			pet=data.get("pet")
			if pet:
				pet_obj=FichaPet.objects.create(ficha=ficha, nome=pet["nome"], tipo=pet.get("tipo",""), genero=pet.get("genero",""))
				for i,texto in enumerate(pet.get("efeitos",[])):
					FichaPetEfeito.objects.create(pet=pet_obj, texto=texto, order=i)
			for i,did in enumerate(data.get("deuses_ids",[])):
				FichaDeidade.objects.create(ficha=ficha, deidade_id=did, order=i)
			for mid in data.get("modulos_ids",[]):
				FichaModulo.objects.create(ficha=ficha, modulo_id=mid)
		return ficha.nome

	@database_sync_to_async
	def db_update_ficha(self, ficha_id, data):
		from django.db import transaction
		from .models import Ficha, FichaEfeito, FichaItemInventario, FichaPet, FichaPetEfeito, FichaDeidade, FichaModulo
		with transaction.atomic():
			ficha=Ficha.objects.get(id=ficha_id, owner=self.user)
			ficha.nome=data["nome"]
			ficha.descricao=data["descricao"]
			ficha.sexo=data["sexo"]
			ficha.eh_semideus=data.get("eh_semideus",False)
			ficha.sabe_que_eh_semideus=data.get("sabe_que_eh_semideus",False)
			ficha.historia=data.get("historia","")
			ficha.dracmas=data.get("dracmas",0)
			ficha.medo=data.get("medo","")
			ficha.vicio=data.get("vicio","")
			ficha.xp=data.get("xp",0)
			ficha.save()
			ficha.efeitos.all().delete()
			for i,texto in enumerate(data.get("efeitos",[])):
				FichaEfeito.objects.create(ficha=ficha, texto=texto, order=i)
			ficha.inventario.all().delete()
			for i,item in enumerate(data.get("inventario",[])):
				FichaItemInventario.objects.create(ficha=ficha, nome=item["nome"], categoria=item["categoria"], order=i)
			FichaPet.objects.filter(ficha=ficha).delete()
			pet=data.get("pet")
			if pet:
				pet_obj=FichaPet.objects.create(ficha=ficha, nome=pet["nome"], tipo=pet.get("tipo",""), genero=pet.get("genero",""))
				for i,texto in enumerate(pet.get("efeitos",[])):
					FichaPetEfeito.objects.create(pet=pet_obj, texto=texto, order=i)
			if "deuses_ids" in data:
				ficha.linhagem.all().delete()
				for i,did in enumerate(data.get("deuses_ids",[])):
					FichaDeidade.objects.create(ficha=ficha, deidade_id=did, order=i)
			if "modulos_ids" in data:
				ficha.modulos_atribuidos.all().delete()
				for mid in data.get("modulos_ids",[]):
					FichaModulo.objects.create(ficha=ficha, modulo_id=mid)
		return ficha.nome

	@database_sync_to_async
	def db_invite_user(self, username):
		from .models import Table, TableInvite
		User=get_user_model()
		try:
			recipient=User.objects.get(username=username)
		except User.DoesNotExist:
			return None, "not_found"
		try:
			table=Table.objects.get(token=self.table_token)
		except Table.DoesNotExist:
			return None, "not_found"
		TableInvite.objects.get_or_create(table=table, invited_user=recipient)
		return recipient, None
