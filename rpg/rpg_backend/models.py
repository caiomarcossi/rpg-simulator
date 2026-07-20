import uuid
from django.conf import settings
from django.db import models
from django.db.models.signals import post_save
from django.dispatch import receiver

class UserProfile(models.Model):
	gender_choices=[
		("not_informed", "gender_not_informed"),
		("male", "gender_male"),
		("female", "gender_female"),
		("other", "gender_other"),
	]

	language_choices=[
		("pt-BR", "language_pt_br"),
		("en", "language_en"),
	]
	user=models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="profile")
	full_name=models.CharField(max_length=150, blank=True)
	gender=models.CharField(max_length=20, choices=gender_choices, default="not_informed")
	birth_date=models.DateField(null=True, blank=True)
	default_language=models.CharField(max_length=10, choices=language_choices, default="pt-BR")
	created_at=models.DateTimeField(auto_now_add=True)
	updated_at=models.DateTimeField(auto_now=True)

	def __str__(self):
		return self.full_name or self.user.username

@receiver(post_save, sender=settings.AUTH_USER_MODEL)
def create_user_profile(sender, instance, created, **kwargs):
	if created:
		UserProfile.objects.create(user=instance)

PUBLISH_CHOICES=[
	("private", "publish_private"),
	("public", "publish_public"),
	("restricted", "publish_restricted"),
]

class World(models.Model):
	owner=models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="worlds")
	nome=models.CharField(max_length=120)
	desc=models.TextField(blank=True)
	historia=models.TextField(blank=True)
	usa_linhagem_divina=models.BooleanField(default=True)
	max_deuses_linhagem=models.PositiveSmallIntegerField(default=1)
	moeda_nome=models.CharField(max_length=40, blank=True)
	publish_status=models.CharField(max_length=12, choices=PUBLISH_CHOICES, default="private")
	source=models.ForeignKey("self", on_delete=models.SET_NULL, null=True, blank=True, related_name="forks")
	created_at=models.DateTimeField(auto_now_add=True)
	updated_at=models.DateTimeField(auto_now=True)

	class Meta:
		ordering=["nome"]

	def __str__(self):
		return f"{self.nome} ({self.owner.username})"

	def moeda_label(self):
		return self.moeda_nome.strip() or "moeda"

class Table(models.Model):
	token=models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
	owner=models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="owned_tables")
	members=models.ManyToManyField(settings.AUTH_USER_MODEL, related_name="tables", blank=True)
	is_private=models.BooleanField(default=False)
	active_world=models.ForeignKey(World, on_delete=models.SET_NULL, null=True, blank=True, related_name="tables")
	created_at=models.DateTimeField(auto_now_add=True)

	def __str__(self):
		return f"mesa de {self.owner.username}"

class FriendRequest(models.Model):
	sender=models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="sent_requests")
	receiver=models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="received_requests")
	created_at=models.DateTimeField(auto_now_add=True)

	class Meta:
		unique_together=("sender", "receiver")

	def __str__(self):
		return f"{self.sender.username} → {self.receiver.username}"

class Friendship(models.Model):
	user=models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="friendships")
	friend=models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="friend_of")
	created_at=models.DateTimeField(auto_now_add=True)

	class Meta:
		unique_together=("user", "friend")

	def __str__(self):
		return f"{self.user.username} ↔ {self.friend.username}"

class TableInvite(models.Model):
	table=models.ForeignKey(Table, on_delete=models.CASCADE, related_name="invites")
	invited_user=models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="table_invites")
	created_at=models.DateTimeField(auto_now_add=True)

	class Meta:
		unique_together=("table", "invited_user")

	def __str__(self):
		return f"{self.invited_user.username} → {self.table}"

class Ficha(models.Model):
	sexo_choices=[
		("masculino", "sexo_masculino"),
		("feminino", "sexo_feminino"),
	]

	owner=models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="fichas")
	world=models.ForeignKey(World, on_delete=models.CASCADE, related_name="fichas")
	nome=models.CharField(max_length=120)
	descricao=models.TextField()
	sexo=models.CharField(max_length=10, choices=sexo_choices)
	eh_semideus=models.BooleanField(default=False)
	sabe_que_eh_semideus=models.BooleanField(default=False)
	historia=models.TextField(blank=True)
	dracmas=models.PositiveIntegerField(default=0)
	medo=models.CharField(max_length=200, blank=True)
	vicio=models.CharField(max_length=200, blank=True)
	xp=models.PositiveIntegerField(default=0)
	publish_status=models.CharField(max_length=12, choices=PUBLISH_CHOICES, default="private")
	created_at=models.DateTimeField(auto_now_add=True)
	updated_at=models.DateTimeField(auto_now=True)

	class Meta:
		ordering=["nome"]

	def __str__(self):
		return f"{self.nome} ({self.owner.username})"

	def level(self):
		return self.xp//1000

class FichaPet(models.Model):
	ficha=models.OneToOneField(Ficha, on_delete=models.CASCADE, related_name="pet")
	nome=models.CharField(max_length=120)
	tipo=models.CharField(max_length=120, blank=True)
	genero=models.CharField(max_length=40, blank=True)

	def __str__(self):
		return f"{self.nome} ({self.ficha.nome})"

class FichaPetEfeito(models.Model):
	pet=models.ForeignKey(FichaPet, on_delete=models.CASCADE, related_name="efeitos")
	texto=models.CharField(max_length=300)
	order=models.PositiveSmallIntegerField(default=0)

	class Meta:
		ordering=["order", "id"]

	def __str__(self):
		return self.texto

class FichaEfeito(models.Model):
	ficha=models.ForeignKey(Ficha, on_delete=models.CASCADE, related_name="efeitos")
	texto=models.CharField(max_length=300)
	order=models.PositiveSmallIntegerField(default=0)

	class Meta:
		ordering=["order", "id"]

	def __str__(self):
		return self.texto

class FichaItemInventario(models.Model):
	categoria_choices=[
		("comida", "categoria_comida"),
		("pocao", "categoria_pocao"),
		("item_especial", "categoria_item_especial"),
		("outros", "categoria_outros"),
	]
	ficha=models.ForeignKey(Ficha, on_delete=models.CASCADE, related_name="inventario")
	nome=models.CharField(max_length=150)
	categoria=models.CharField(max_length=20, choices=categoria_choices, default="outros")
	order=models.PositiveSmallIntegerField(default=0)

	class Meta:
		ordering=["order", "id"]

	def __str__(self):
		return f"{self.nome} ({self.categoria})"

class Deity(models.Model):
	sexo_choices=[
		("masculino", "sexo_masculino"),
		("feminino", "sexo_feminino"),
	]
	world=models.ForeignKey(World, on_delete=models.CASCADE, related_name="deuses")
	nome=models.CharField(max_length=120)
	dominio=models.CharField(max_length=200)
	sexo=models.CharField(max_length=10, choices=sexo_choices, blank=True)
	desc_fisica=models.TextField(blank=True)
	medo=models.CharField(max_length=200, blank=True)
	vantagens=models.TextField(blank=True)
	pais=models.ManyToManyField("self", symmetrical=False, related_name="filhos", blank=True)
	created_at=models.DateTimeField(auto_now_add=True)

	class Meta:
		ordering=["nome"]
		verbose_name_plural="deities"

	def __str__(self):
		return f"{self.nome} ({self.world.nome})"

class FichaDeidade(models.Model):
	ficha=models.ForeignKey(Ficha, on_delete=models.CASCADE, related_name="linhagem")
	deidade=models.ForeignKey(Deity, on_delete=models.CASCADE, related_name="fichas")
	order=models.PositiveSmallIntegerField(default=0)

	class Meta:
		ordering=["order", "id"]
		unique_together=("ficha", "deidade")

class Materia(models.Model):
	world=models.ForeignKey(World, on_delete=models.CASCADE, related_name="materias")
	nome=models.CharField(max_length=150)
	desc=models.TextField(blank=True)
	deuses=models.ManyToManyField(Deity, related_name="materias", blank=True)
	modulo_counter=models.PositiveIntegerField(default=0)
	created_at=models.DateTimeField(auto_now_add=True)

	class Meta:
		ordering=["nome"]
		verbose_name_plural="materias"

	def __str__(self):
		return f"{self.nome} ({self.world.nome})"

class Modulo(models.Model):
	materia=models.ForeignKey(Materia, on_delete=models.CASCADE, related_name="modulos")
	numero=models.PositiveIntegerField()
	desc=models.TextField(blank=True)

	class Meta:
		ordering=["numero"]

	def __str__(self):
		return f"Módulo {self.numero} ({self.materia.nome})"

class Habilidade(models.Model):
	tipo_choices=[
		("magia", "tipo_magia"),
		("habilidade", "tipo_habilidade"),
	]
	modulo=models.ForeignKey(Modulo, on_delete=models.CASCADE, related_name="habilidades")
	nome=models.CharField(max_length=150)
	descricao=models.TextField(blank=True)
	tipo=models.CharField(max_length=12, choices=tipo_choices, default="habilidade")
	vantagem=models.CharField(max_length=200, blank=True)
	order=models.PositiveSmallIntegerField(default=0)

	class Meta:
		ordering=["order", "id"]
		verbose_name_plural="habilidades"

	def __str__(self):
		return self.nome

class FichaModulo(models.Model):
	ficha=models.ForeignKey(Ficha, on_delete=models.CASCADE, related_name="modulos_atribuidos")
	modulo=models.ForeignKey(Modulo, on_delete=models.CASCADE, related_name="fichas")

	class Meta:
		unique_together=("ficha", "modulo")

class Item(models.Model):
	world=models.ForeignKey(World, on_delete=models.CASCADE, related_name="itens")
	deus=models.ForeignKey(Deity, on_delete=models.CASCADE, related_name="itens")
	nome=models.CharField(max_length=150)
	desc_fisica=models.TextField(blank=True)
	efeitos=models.TextField(blank=True)
	created_at=models.DateTimeField(auto_now_add=True)

	class Meta:
		ordering=["nome"]

	def __str__(self):
		return f"{self.nome} ({self.world.nome})"

class Diario(models.Model):
	world=models.ForeignKey(World, on_delete=models.CASCADE, related_name="diarios")
	nome=models.CharField(max_length=150)
	created_at=models.DateTimeField(auto_now_add=True)

	class Meta:
		ordering=["nome"]

	def __str__(self):
		return f"{self.nome} ({self.world.nome})"

class DiarioEntrada(models.Model):
	diario=models.ForeignKey(Diario, on_delete=models.CASCADE, related_name="entradas")
	texto=models.TextField()
	created_at=models.DateTimeField(auto_now_add=True)

	class Meta:
		ordering=["created_at", "id"]
